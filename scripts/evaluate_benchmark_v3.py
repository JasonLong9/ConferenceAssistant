"""Run Benchmark V3 against the real production API, Worker, MySQL, Milvus, Redis and LLM.

Measures:
  1. Cross-meeting & single-meeting QA (24 frozen questions):
     - strict pass rate (status + all fact groups + required sources; refusal = abstained)
     - subquestion coverage (separate automated quote-verified check when applicable)
     - fact-group hit rate
     - provenance validity (id_valid, exact text/line match, audio Range 206)
     - claim semantic support rate (workflow verifier + independent quote-verified second-pass audit)
     - latency mean / median (P50) / P95 (seconds)
     - token usage delta & estimated CNY cost (from API /api/agent/metrics)
  2. Real Chinese audio decision & action extraction (minutes.generate on frozen transcripts):
     - strict completeness on AISHELL-4 clothing (D 2, A 6), closing (D 2, A 7), Taipei (D 3, A 4)
     - negative-control precision on untouched fresh / bakery / daily recordings
     - wall-clock seconds, token usage, and estimated CNY cost per meeting

Note: Independent semantic audit is an automated second-pass LLM review that verifies
every positive support quote literally appears in the cited evidence chunk; it is NOT
a replacement for double-blind human annotation.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import statistics
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from opencc import OpenCC

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_SIMPLIFY = OpenCC("t2s")


def norm(text: str) -> str:
    return "".join(c for c in _SIMPLIFY.convert(unicodedata.normalize("NFKC", text or "")).casefold() if c.isalnum())


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, int(pct * len(ordered) + 0.9999) - 1))
    return round(ordered[idx], 3)


def usage_diff(before: dict[str, Any] | None, after: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    out = {}
    for k, v in after.items():
        if isinstance(v, (int, float)) and isinstance(before.get(k), (int, float)):
            out[k] = round(v - before[k], 4) if isinstance(v, float) else v - before[k]
    return out


def estimate_cost_cny(usage: dict[str, Any] | None, pricing: dict[str, float]) -> float | None:
    if not isinstance(usage, dict):
        return None
    if usage.get("requests", 0) != usage.get("reported_requests", 0):
        return None
    prompt = usage.get("prompt_tokens", 0)
    cached = usage.get("cached_prompt_tokens", 0)
    completion = usage.get("completion_tokens", 0)
    cost = ((prompt - cached) * pricing["input"] + cached * pricing["cached_input"] + completion * pricing["output"]) / 1_000_000
    return round(cost, 6)


def load_manifest(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text("utf-8"))
    if data.get("schema_version") == "3.2-proposed-ai-revision":
        if data["base_frozen_file"] != "eval_data/benchmark_v3.json":
            raise ValueError("Expected frozen V3")
        manifest = load_manifest(ROOT / data["base_frozen_file"])
        specs = data["minutes_benchmark"]
        if specs.keys() != manifest["minutes_benchmark"].keys():
            raise ValueError("Changed meeting set")
        for key, original in manifest["minutes_benchmark"].items():
            spec = specs[key]
            if spec["meeting_key"] != original["meeting_key"] or spec.get("decision_forbidden") != original.get("decision_forbidden"):
                raise ValueError(f"Changed meeting or exclusions: {key}")
            if not (original["actions"] or original["decisions"]) and spec != original:
                raise ValueError(f"Changed control: {key}")
        manifest.update(version=data["schema_version"], minutes_benchmark=specs)
        return manifest
    if data.get("schema_version") != "3.1-expanded-ai-draft":
        return data
    if data.get("base_frozen_file") != "eval_data/benchmark_v3.json":
        raise ValueError("Expected the frozen V3 baseline")
    manifest = json.loads((ROOT / data["base_frozen_file"]).read_text("utf-8"))
    manifest["version"] = data["schema_version"]
    for key, categories in data["added_references"].items():
        spec = manifest["minutes_benchmark"][key]
        if not (spec["actions"] or spec["decisions"]) or key in data["holdout_negative_controls"]:
            raise ValueError(f"Cannot extend negative control {key}")
        for category, rows in categories.items():
            if category not in ("actions", "decisions"):
                raise ValueError(category)
            for row in rows:
                if not row["source_segments"] or not row["must_include"] or any(
                    ref["id"] == row["id"] or ref["must_include"] == row["must_include"]
                    for ref in spec[category]
                ):
                    raise ValueError(f"Missing evidence or duplicate reference {key}/{row['id']}")
                spec[category].append(row)
    return manifest


def check_item_match(text: str, groups: list[list[str]]) -> bool:
    cleaned = norm(text)
    return all(any(norm(term) in cleaned for term in group) for group in groups)


def reference_alignment(texts, annotations):
    """One-to-one lexical alignment with the frozen reference checklist.

    An unmatched output may still be a legitimate item outside the checklist.
    These scores describe checklist alignment, not open-world semantic F1.
    """
    edges = [[i for i, item in enumerate(annotations) if check_item_match(text, item["must_include"])] for text in texts]
    matched_to = {}

    def assign(output_index, visited):
        for ref_index in edges[output_index]:
            if ref_index in visited:
                continue
            visited.add(ref_index)
            if ref_index not in matched_to or assign(matched_to[ref_index], visited):
                matched_to[ref_index] = output_index
                return True
        return False

    for index in range(len(texts)):
        assign(index, set())
    return alignment_metrics(len(matched_to), len(texts), len(annotations))


def alignment_metrics(matched, predicted, reference):
    precision = matched / predicted if predicted else None
    recall = matched / reference if reference else None
    f1 = 2 * matched / (predicted + reference) if predicted or reference else None
    return {"matched": matched, "predicted": predicted, "reference": reference,
            "precision": round(precision, 4) if precision is not None else None,
            "recall": round(recall, 4) if recall is not None else None,
            "f1": round(f1, 4) if f1 is not None else None}


def score_minutes(minutes: dict[str, list[dict[str, Any]]], spec: dict[str, Any]) -> dict[str, Any]:
    decisions = [row.get("text", "") for row in (minutes or {}).get("决定") or []]
    actions = [row.get("text", "") for row in (minutes or {}).get("待办") or []]
    d_hits = {item["id"]: any(check_item_match(txt, item["must_include"]) for txt in decisions)
              for item in spec.get("decisions", [])}
    a_hits = {item["id"]: any(check_item_match(txt, item["must_include"]) for txt in actions)
              for item in spec.get("actions", [])}
    forbidden_hits = [
        group for group in spec.get("decision_forbidden", [])
        if any(any(norm(term) in norm(txt) for term in group) for txt in decisions)
    ]
    res = {
        "decision_count": len(decisions),
        "action_count": len(actions),
        "decision_hits": d_hits,
        "decisions_matched": sum(d_hits.values()),
        "decisions_total": len(d_hits),
        "action_hits": a_hits,
        "actions_matched": sum(a_hits.values()),
        "actions_total": len(a_hits),
        "decision_forbidden_hits": forbidden_hits,
        "decision_reference_alignment": reference_alignment(decisions, spec.get("decisions", [])),
        "action_reference_alignment": reference_alignment(actions, spec.get("actions", [])),
    }
    if "max_decisions" in spec:
        res["max_decisions"] = spec["max_decisions"]
        res["negative_control_pass"] = len(decisions) <= spec["max_decisions"]
    return res


def independent_claim_audit(client, question: str, answer_payload: dict[str, Any]) -> dict[str, Any]:
    """Second-pass automated LLM audit requiring verbatim support quotes in cited chunks.

    Clearly NOT a human annotation. Any positive support claim whose quote does not
    literally appear in the cited source (after whitespace/NFKC normalization) is rejected.
    """
    sources_by_id = {s["chunk_id"]: s for s in answer_payload.get("sources") or []}
    claims = answer_payload.get("claims") or []
    if not claims:
        return {"method": "quote_verified_llm_audit", "claims_total": 0, "supported": 0, "unsupported": 0, "unknown": 0, "details": []}
    # Deduplicate by (claim_text, chunk_id)
    details = []
    supported = unsupported = unknown = 0
    # Group citations by claim text so multi-chunk claims are audited jointly
    grouped: dict[str, list[str]] = {}
    for c in claims:
        text = (c.get("text") or "").strip()
        cid = c.get("citation_chunk_id")
        if text and cid:
            grouped.setdefault(text, [])
            if cid not in grouped[text]:
                grouped[text].append(cid)
    for claim_text, cids in grouped.items():
        evidence_blocks = []
        combined_text = ""
        for idx, cid in enumerate(cids, 1):
            src = sources_by_id.get(cid)
            if not src:
                evidence_blocks.append(f"[E{idx}] MISSING_SOURCE ({cid})")
            else:
                content = src.get("content") or ""
                evidence_blocks.append(f"[E{idx}] meeting={src.get('meeting_name') or src.get('meeting_id')}:\n{content}")
                combined_text += "\n" + content
        system = (
            "你是严格的引文审计员。判断主张是否被所给证据直接支持，允许繁体/简体等价字和轻微上下文同音转写，但禁止推断原文没有的数字、日期、责任人或正式决定。"
            '若 supports=true，必须在 support_quote 中逐字复制证据里最直接支持该主张的连续片段（至少4个字符）。'
            '只输出 JSON：{"supports": true|false|null, "support_quote": "逐字片段或空串", "reason": "简短理由"}。'
        )
        user = f"问题：{question}\n主张：{claim_text}\n证据：\n" + "\n\n".join(evidence_blocks)
        try:
            verdict = client.complete_json(system, user)
        except Exception as exc:
            details.append({"claim": claim_text, "citations": cids, "supports": None, "quote_verified": False, "reason": type(exc).__name__})
            unknown += 1
            continue
        raw_sup = verdict.get("supports")
        quote = str(verdict.get("support_quote") or "").strip()
        # Verify quote literally appears in cited evidence (whitespace-insensitive, t2s normalized).
        # Allow "..." / "…" ellipsis ONLY when every contiguous span (>=2 chars) exists verbatim.
        combined_norm = norm(combined_text)
        quote_parts = [norm(p) for p in re.split(r"\.{2,}|…+", quote) if norm(p)]
        quote_ok = bool(quote_parts) and all(len(p) >= 2 and p in combined_norm for p in quote_parts)
        if raw_sup is True and quote_ok:
            sup = True
            supported += 1
        elif raw_sup is False:
            sup = False
            unsupported += 1
        else:
            sup = None if raw_sup is None else False
            if sup is False:
                unsupported += 1
            else:
                unknown += 1
        details.append({
            "claim": claim_text,
            "citations": cids,
            "supports": sup,
            "raw_supports": raw_sup,
            "quote": quote,
            "quote_verified": quote_ok,
            "reason": str(verdict.get("reason") or ""),
        })
    return {
        "method": "quote_verified_llm_audit",
        "claims_total": len(grouped),
        "supported": supported,
        "unsupported": unsupported,
        "unknown": unknown,
        "support_rate": round(supported / len(grouped), 4) if grouped else None,
        "details": details,
    }


def score_subquestions(client, fixture: dict[str, Any], answer_text: str) -> dict[str, Any]:
    subs = fixture.get("subquestions") or []
    if fixture.get("refuse"):
        return {"total": len(subs), "answered": 0, "per_sub": []}
    if not subs:
        return {"total": 0, "answered": 0, "per_sub": []}
    if not answer_text.strip():
        return {"total": len(subs), "answered": 0, "per_sub": [False] * len(subs)}
    # Fast deterministic fallback isn't sufficient for subquestion credit, so use concise LLM check
    system = (
        "检查回答是否明确、正确地涵盖了每个子问题。仅根据回答内容判断，不要自行补充。"
        '只输出 JSON：{"covered": [true/false, ...]}，数组长度与子问题数量严格一致。'
    )
    user = json.dumps({"子问题": subs, "回答": answer_text}, ensure_ascii=False)
    try:
        resp = client.complete_json(system, user)
        arr = resp.get("covered")
        if isinstance(arr, list) and len(arr) == len(subs) and all(isinstance(x, bool) for x in arr):
            return {"total": len(subs), "answered": sum(arr), "per_sub": arr}
    except Exception:
        pass
    return {"total": len(subs), "answered": 0, "per_sub": [None] * len(subs)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--manifest", type=Path, default=ROOT / "eval_data/benchmark_v3.json")
    parser.add_argument("--reuse-setup", type=Path, help="Reuse exact uploaded meeting_id/task_id map from a previous V3 run report.json")
    parser.add_argument("--skip-minutes", action="store_true")
    parser.add_argument("--skip-qa", action="store_true")
    parser.add_argument("--skip-audit", action="store_true")
    parser.add_argument("--resume", action="store_true", help="Resume incomplete QA/minutes from output/report.json")
    parser.add_argument("--label", default="run")
    parser.add_argument("--base", default="http://127.0.0.1:8090")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    load_dotenv(ROOT / ".env", override=False)

    manifest = load_manifest(args.manifest)
    if args.resume and (args.output / "report.json").is_file():
        prior = json.loads((args.output / "report.json").read_text("utf-8"))
        if prior.get("version") != manifest["version"]:
            parser.error("Cannot resume with a different benchmark version")
    pricing = manifest["pricing_cny_per_million"]
    reuse = json.loads(args.reuse_setup.read_text("utf-8")) if args.reuse_setup else None

    from meeting_rag.auth import AuthStore
    from meeting_rag.real_agent import ChatClient
    from meeting_rag import minutes as minutes_mod

    auth = AuthStore(os.environ["CONFERENCE_MYSQL_DSN"], os.environ["CONFERENCE_JWT_SECRET"], ttl=3600)
    suffix = secrets.token_hex(4)
    username, password = f"bench-v3-{suffix}", secrets.token_urlsafe(32)
    auth.set_user(username, password, ["operator"], [])
    session = requests.Session()
    audit_client = ChatClient()

    report_path = args.output / "report.json"
    if args.resume and report_path.is_file():
        report = json.loads(report_path.read_text("utf-8"))
        reuse = reuse or report
    else:
        report = {
            "version": manifest["version"],
            "label": args.label,
            "model": audit_client.model,
            "pricing_cny_per_million": pricing,
            "meetings": {},
            "qa": [],
            "minutes": {},
            "summary": {},
        }

    def save():
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")

    token_issued_at = 0.0

    def ensure_login():
        nonlocal token_issued_at
        if time.monotonic() - token_issued_at < 500:
            return
        resp = requests.post(args.base + "/api/auth/login", json={"username": username, "password": password}, timeout=30)
        resp.raise_for_status()
        session.headers["Authorization"] = "Bearer " + resp.json()["access_token"]
        token_issued_at = time.monotonic()

    def call(method: str, route: str, **kwargs):
        ensure_login()
        started = time.perf_counter()
        resp = session.request(method, args.base + route, timeout=300, **kwargs)
        if resp.status_code == 401:
            token_issued_at_reset = 0.0
            r2 = requests.post(args.base + "/api/auth/login", json={"username": username, "password": password}, timeout=30)
            r2.raise_for_status()
            session.headers["Authorization"] = "Bearer " + r2.json()["access_token"]
            resp = session.request(method, args.base + route, timeout=300, **kwargs)
        resp.raise_for_status()
        elapsed = round(time.perf_counter() - started, 3)
        return (resp.json() if resp.content else None), elapsed

    def upload_and_wait(key: str, mid: str, file_tuple):
        started = time.perf_counter()
        res, up_sec = call("POST", "/api/process/upload", data={"meeting_id": mid}, files={"file": file_tuple})
        tid = res["task_id"]
        entry = {"meeting_id": mid, "task_id": tid, "upload_seconds": up_sec, "phases": []}
        report["meetings"][key] = entry
        save()
        print(f"uploaded {key} -> {tid} ({up_sec}s)", flush=True)
        while time.perf_counter() - started < 1200:
            st, _ = call("GET", f"/api/process/tasks/{tid}")
            phase = [st["stage"], st.get("index_status")]
            if not entry["phases"] or entry["phases"][-1]["phase"] != phase:
                entry["phases"].append({"phase": phase, "seconds": round(time.perf_counter() - started, 3)})
            if st["status"] == "failed" or st.get("index_status") == "failed":
                raise RuntimeError(f"Task failed for {key}: {st.get('error')}")
            if st["status"] == "succeeded" and st.get("index_status") == "ready":
                entry["total_seconds"] = round(time.perf_counter() - started, 3)
                save()
                print(f"ready {key} in {entry['total_seconds']}s", flush=True)
                return entry
            time.sleep(1.0)
        raise TimeoutError(f"Task timed out for {key}")

    # Verify API is reachable
    deadline = time.monotonic() + 45
    while True:
        try:
            if requests.get(args.base + "/app/", timeout=3).status_code == 200:
                break
        except requests.RequestException:
            pass
        if time.monotonic() >= deadline:
            raise TimeoutError("Production API not ready on " + args.base)
        time.sleep(1)

    try:
        ensure_login()

        # 1. Resolve all meeting_id / task_id entries (reuse exact frozen transcripts/chunks!)
        for key, spec in manifest["audio_meetings"].items():
            if reuse and key in reuse.get("meetings", {}):
                report["meetings"][key] = reuse["meetings"][key]
            elif spec["kind"] == "reuse":
                # Verify it exists and is ready
                st, _ = call("GET", f"/api/process/tasks/{spec['task_id']}")
                assert st["status"] == "succeeded" and st.get("index_status") == "ready", f"{key} not ready: {st}"
                report["meetings"][key] = {
                    "meeting_id": spec["meeting_id"],
                    "task_id": spec["task_id"],
                    "reused": True,
                }
            else:
                path = ROOT / spec["local_path"]
                with path.open("rb") as fh:
                    upload_and_wait(key, f"BenchmarkV3-{key}-{suffix}", (path.name, fh))
        for item in manifest["controlled_meetings"]:
            key = item["id"]
            if reuse and key in reuse.get("meetings", {}):
                report["meetings"][key] = reuse["meetings"][key]
            else:
                upload_and_wait(key, f"BenchmarkV3-{key}-{suffix}", (f"{key}.txt", "\n".join(item["lines"]).encode("utf-8")))
        save()

        # Fetch task results cache for provenance checks & minutes benchmark
        results_cache: dict[str, dict[str, Any]] = {}
        def get_task_result(key: str) -> dict[str, Any]:
            if key not in results_cache:
                tid = report["meetings"][key]["task_id"]
                results_cache[key], _ = call("GET", f"/api/process/tasks/{tid}/result")
            return results_cache[key]

        # 2. Run QA Benchmark (24 frozen questions) through REAL /api/agent/ask
        if not args.skip_qa:
            done_qa = {row["id"] for row in report["qa"]}
            metrics_before, _ = call("GET", "/api/agent/metrics")
            before_usage = metrics_before.get("usage")
            for fixture in manifest["qa_questions"]:
                if fixture["id"] in done_qa:
                    continue
                id_to_key = {report["meetings"][k]["meeting_id"]: k for k in fixture["scope"]}
                q_before, _ = call("GET", "/api/agent/metrics")
                answer, elapsed = call("POST", "/api/agent/ask", json={
                    "meeting_ids": list(id_to_key.keys()),
                    "question": fixture["question"],
                })
                q_after, _ = call("GET", "/api/agent/metrics")
                q_usage = usage_diff(q_before.get("usage"), q_after.get("usage"))

                ans_text = answer.get("answer") or ""
                ans_norm = norm(ans_text)
                facts = [any(norm(term) in ans_norm for term in grp) for grp in fixture.get("groups", [])]
                seen_keys = set()
                source_checks = []
                for src in answer.get("sources") or []:
                    key = id_to_key.get(src.get("meeting_id"))
                    assert key, f"out-of-scope citation in {fixture['id']}: {src.get('meeting_id')}"
                    seen_keys.add(key)
                    row = report["meetings"][key]
                    res = get_task_result(key)
                    audio_ok = text_ok = None
                    if src.get("audio_task_id"):
                        rng = session.get(args.base + f"/api/process/tasks/{src['audio_task_id']}/audio",
                                          headers={"Range": "bytes=0-63"}, timeout=20)
                        audio_ok = (rng.status_code == 206 and src["audio_task_id"] == row["task_id"])
                        if audio_ok and src.get("start_time") is not None and src.get("end_time") is not None:
                            parts = [seg["text"].strip() for seg in res["segments"]
                                     if seg.get("start") is not None and seg.get("end") is not None
                                     and seg["start"] >= src["start_time"] - 1e-6 and seg["end"] <= src["end_time"] + 1e-6]
                            text_ok = src["content"].replace("\n", "").strip() == "".join(parts)
                    elif src.get("line_start") is not None and src.get("task_id"):
                        seg_text = "\n".join(seg["text"] for seg in res["segments"]
                                             if src["line_start"] <= seg.get("line_start", -1) <= src["line_end"])
                        text_ok = (src["task_id"] == row["task_id"] and src["content"] in seg_text)
                    source_checks.append({"key": key, "audio_ok": audio_ok, "text_ok": text_ok})

                req_ok = set(fixture.get("sources", [])) <= seen_keys
                if fixture.get("refuse"):
                    passed = answer["status"] == "abstained"
                elif fixture.get("partial_expected"):
                    passed = (answer["status"] == "answered" and all(facts) and req_ok
                              and any(w in ans_text for w in ("缺少", "不足", "未提及", "无法", "没有")))
                else:
                    passed = (answer["status"] == "answered" and all(facts) and req_ok)

                claims = answer.get("claims") or []
                wf_supported = sum(1 for c in claims if c.get("semantic_support") is True)
                wf_valid_ids = sum(1 for c in claims if c.get("id_valid") is True)

                audit = (None if args.skip_audit or answer["status"] != "answered"
                         else independent_claim_audit(audit_client, fixture["question"], answer))
                subq = (None if args.skip_audit
                        else score_subquestions(audit_client, fixture, ans_text))

                row_out = {
                    "id": fixture["id"],
                    "category": fixture["category"],
                    "refuse": bool(fixture.get("refuse")),
                    "partial_expected": bool(fixture.get("partial_expected")),
                    "status": answer["status"],
                    "seconds": elapsed,
                    "retry_count": answer.get("retry_count", 0),
                    "facts": facts,
                    "required_sources_ok": req_ok,
                    "pass": passed,
                    "source_checks": source_checks,
                    "claims_total": len(claims),
                    "claims_id_valid": wf_valid_ids,
                    "claims_wf_supported": wf_supported,
                    "usage": q_usage,
                    "estimated_cost_cny": estimate_cost_cny(q_usage, pricing),
                    "audit": audit,
                    "subquestions": subq,
                    "answer": answer,
                }
                report["qa"].append(row_out)
                save()
                print(f"QA {fixture['id']:3s} pass={str(passed):5s} {elapsed:5.2f}s status={answer['status']:9s} "
                      f"facts={sum(facts)}/{len(facts)} claims={wf_supported}/{len(claims)} "
                      f"audit={audit['supported'] if audit else '-'}/{audit['claims_total'] if audit else '-'}",
                      flush=True)
            metrics_after, _ = call("GET", "/api/agent/metrics")
            # Sum per-question usage so --resume stays exact even across restarts.
            q_usages = [r["usage"] for r in report["qa"] if isinstance(r.get("usage"), dict)]
            if q_usages:
                total_qa_usage = {k: round(sum(u.get(k, 0) for u in q_usages), 4) if isinstance(q_usages[0].get(k), float)
                                  else sum(u.get(k, 0) for u in q_usages) for k in q_usages[0]}
            else:
                total_qa_usage = usage_diff(before_usage, metrics_after.get("usage"))
            report["qa_usage_total"] = total_qa_usage
            report["qa_estimated_cost_cny"] = estimate_cost_cny(total_qa_usage, pricing)

        # 3. Run Real-Audio Decision & Action Extraction Benchmark (minutes.generate on frozen segments)
        if not args.skip_minutes:
            for mkey, spec in manifest["minutes_benchmark"].items():
                if mkey in report["minutes"]:
                    continue
                res = get_task_result(spec["meeting_key"])
                segments = res["segments"]
                m_client = ChatClient()
                coverage: dict[str, Any] = {}
                started = time.perf_counter()
                secs = minutes_mod.generate(m_client, segments, coverage=coverage)
                elapsed = round(time.perf_counter() - started, 3)
                m_usage = m_client.usage_snapshot()
                score = score_minutes(secs, spec)
                report["minutes"][mkey] = {
                    "seconds": elapsed,
                    "coverage": coverage,
                    "usage": m_usage,
                    "estimated_cost_cny": estimate_cost_cny(m_usage, pricing),
                    "score": score,
                    "minutes": secs,
                }
                save()
                print(f"MIN {mkey:17s} {elapsed:5.2f}s "
                      f"D={score['decisions_matched']}/{score['decisions_total']} (cnt={score['decision_count']}) "
                      f"A={score['actions_matched']}/{score['actions_total']} (cnt={score['action_count']}) "
                      f"forb={len(score['decision_forbidden_hits'])} cost={report['minutes'][mkey]['estimated_cost_cny']}",
                      flush=True)

        # 4. Aggregate honest summary metrics
        qa_rows = report["qa"]
        summary: dict[str, Any] = {}
        if qa_rows:
            lats = [r["seconds"] for r in qa_rows]
            all_facts = [f for r in qa_rows for f in r["facts"]]
            all_src = [sc for r in qa_rows for sc in r["source_checks"]]
            text_checked = [sc for sc in all_src if sc["text_ok"] is not None]
            audio_checked = [sc for sc in all_src if sc["audio_ok"] is not None]
            wf_claims_tot = sum(r["claims_total"] for r in qa_rows)
            wf_claims_ok = sum(r["claims_wf_supported"] for r in qa_rows)
            wf_claims_id = sum(r["claims_id_valid"] for r in qa_rows)
            aud_rows = [r["audit"] for r in qa_rows if r.get("audit")]
            aud_tot = sum(a["claims_total"] for a in aud_rows)
            aud_ok = sum(a["supported"] for a in aud_rows)
            aud_bad = sum(a["unsupported"] for a in aud_rows)
            sub_rows = [r["subquestions"] for r in qa_rows if r.get("subquestions") and not r["refuse"]]
            sub_tot = sum(s["total"] for s in sub_rows)
            sub_ok = sum(s["answered"] for s in sub_rows)
            by_cat = {}
            for r in qa_rows:
                by_cat.setdefault(r["category"], []).append(r["pass"])
            summary["qa"] = {
                "total": len(qa_rows),
                "passed": sum(r["pass"] for r in qa_rows),
                "pass_rate": round(sum(r["pass"] for r in qa_rows) / len(qa_rows), 4),
                "fact_hits": sum(all_facts),
                "fact_total": len(all_facts),
                "fact_rate": round(sum(all_facts) / len(all_facts), 4) if all_facts else None,
                "subquestions_answered": sub_ok,
                "subquestions_total": sub_tot,
                "subquestion_coverage": round(sub_ok / sub_tot, 4) if sub_tot else None,
                "claims_total": wf_claims_tot,
                "claims_id_valid_rate": round(wf_claims_id / wf_claims_tot, 4) if wf_claims_tot else None,
                "claims_wf_support_rate": round(wf_claims_ok / wf_claims_tot, 4) if wf_claims_tot else None,
                "audit_claims_total": aud_tot,
                "audit_claims_supported": aud_ok,
                "audit_claims_unsupported": aud_bad,
                "audit_semantic_support_rate": round(aud_ok / aud_tot, 4) if aud_tot else None,
                "source_text_ok": f"{sum(sc['text_ok'] for sc in text_checked)}/{len(text_checked)}",
                "source_audio_ok": f"{sum(sc['audio_ok'] for sc in audio_checked)}/{len(audio_checked)}",
                "mean_seconds": round(statistics.mean(lats), 3),
                "p50_seconds": round(statistics.median(lats), 3),
                "p95_seconds": percentile(lats, 0.95),
                "total_seconds": round(sum(lats), 3),
                "usage": report.get("qa_usage_total"),
                "estimated_cost_cny": report.get("qa_estimated_cost_cny"),
                "by_category": {k: f"{sum(v)}/{len(v)}" for k, v in by_cat.items()},
            }
        min_rows = report["minutes"]
        if min_rows:
            d_m = sum(v["score"]["decisions_matched"] for v in min_rows.values())
            d_t = sum(v["score"]["decisions_total"] for v in min_rows.values())
            a_m = sum(v["score"]["actions_matched"] for v in min_rows.values())
            a_t = sum(v["score"]["actions_total"] for v in min_rows.values())
            forb = sum(len(v["score"]["decision_forbidden_hits"]) for v in min_rows.values())
            neg_rows = [v["score"] for v in min_rows.values() if "negative_control_pass" in v["score"]]
            costs = [v["estimated_cost_cny"] for v in min_rows.values()]
            summary["minutes"] = {
                "meetings": len(min_rows),
                "decisions_matched": d_m,
                "decisions_total": d_t,
                "decision_recall": round(d_m / d_t, 4) if d_t else None,
                "actions_matched": a_m,
                "actions_total": a_t,
                "action_recall": round(a_m / a_t, 4) if a_t else None,
                "forbidden_decision_hits": forb,
                "negative_control_pass": f"{sum(r['negative_control_pass'] for r in neg_rows)}/{len(neg_rows)}",
                "total_seconds": round(sum(v["seconds"] for v in min_rows.values()), 3),
                "total_prompt_tokens": sum(v["usage"]["prompt_tokens"] for v in min_rows.values()),
                "total_completion_tokens": sum(v["usage"]["completion_tokens"] for v in min_rows.values()),
                "total_requests": sum(v["usage"]["requests"] for v in min_rows.values()),
                "estimated_cost_cny": round(sum(costs), 6) if all(c is not None for c in costs) else None,
            }
            # Recompute per meeting so resumed legacy reports also have one-to-one scores.
            scores = [score_minutes(row["minutes"], manifest["minutes_benchmark"][key])
                      for key, row in min_rows.items()]
            for field in ("decision_reference_alignment", "action_reference_alignment"):
                summary["minutes"][field] = alignment_metrics(
                    sum(score[field]["matched"] for score in scores),
                    sum(score[field]["predicted"] for score in scores),
                    sum(score[field]["reference"] for score in scores),
                )
        report["summary"] = summary
        save()
        print("\n=== SUMMARY ===", flush=True)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    finally:
        save()
        auth.disable(username)
        session.close()


if __name__ == "__main__":
    main()
