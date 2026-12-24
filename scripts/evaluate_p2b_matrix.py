"""5-way unified RAG evaluation matrix on Benchmark V3 (BM25 / Vector / Hybrid / Rerank / Adaptive).

Runs against the real live MySQL + Milvus + Redis + BGE ONNX + ONNX Reranker
and real Xing4.1-Preview. Uniformly reports:
  Recall@5, MRR@5, nDCG@5, answer fact accuracy, citation support rate,
  correct refusal rate, P95 latency, and estimated cost per 100 queries (CNY).
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from opencc import OpenCC

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evaluation.metrics import ndcg_at_k, ranking_metrics

_SIMPLIFY = OpenCC("t2s")
SELECTED_IDS = ("R1", "R2", "R5", "P1", "P2", "P4", "D1", "D2", "D3", "H1", "R6", "D8")
MODES = ("bm25", "vector", "hybrid", "rerank", "adaptive")


def norm(text: str) -> str:
    return "".join(c for c in _SIMPLIFY.convert(unicodedata.normalize("NFKC", text or "")).casefold() if c.isalnum())


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = max(0, min(len(s) - 1, int(p * len(s) + 0.9999) - 1))
    return round(s[idx], 3)


def usage_diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    return {
        k: (round(after[k] - before[k], 4) if isinstance(after[k], float) else after[k] - before[k])
        for k in after if isinstance(after[k], (int, float)) and isinstance(before.get(k), (int, float))
    }


def cost_cny(usage: dict[str, Any], *, inp=0.30, cached=0.015, out=1.20) -> float:
    p = max(0, usage.get("prompt_tokens", 0))
    ca = max(0, usage.get("cached_prompt_tokens", 0))
    c = max(0, usage.get("completion_tokens", 0))
    return ((p - ca) * inp + ca * cached + c * out) / 1_000_000.0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    load_dotenv(ROOT / ".env", override=False)

    from meeting_rag.real_agent import ChatClient, build_real_graph, open_production_service
    from meeting_rag.reranker import OnnxReranker
    from meeting_rag.search_cache import RedisSearchCache

    manifest = json.loads((ROOT / "eval_data/benchmark_v3.json").read_text("utf-8"))
    meetings = json.loads((ROOT / ".tmp/benchmark-v3/baseline/report.json").read_text("utf-8"))["meetings"]
    questions = [q for q in manifest["qa_questions"] if q["id"] in SELECTED_IDS]

    reranker = OnnxReranker(os.environ["CONFERENCE_RERANKER_MODEL"], threads=4)
    cache = RedisSearchCache.from_url(os.environ["CONFERENCE_REDIS_URL"]) if os.getenv("CONFERENCE_REDIS_URL") else None
    service = open_production_service(
        ".rag-milvus", search_cache=cache, retrieval="hybrid", reranker=reranker,
        milvus_uri=os.environ["CONFERENCE_MILVUS_URI"],
        milvus_namespace=os.environ["CONFERENCE_MILVUS_NAMESPACE"],
        milvus_token=os.getenv("CONFERENCE_MILVUS_TOKEN"),
        mysql_dsn=os.environ["CONFERENCE_MYSQL_DSN"],
    )
    client = ChatClient()
    report: dict[str, Any] = {
        "model": client.model,
        "questions": [q["id"] for q in questions],
        "modes": {},
        "summary": {},
    }

    def save():
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")

    try:
        # Build ground-truth relevant chunk IDs per answerable question (chunks containing any fact term from required meetings)
        relevant_map: dict[str, list[str]] = {}
        for q in questions:
            if q.get("refuse"):
                relevant_map[q["id"]] = []
                continue
            req_mids = [meetings[k]["meeting_id"] for k in q.get("sources", [])]
            ph = ",".join("?" for _ in req_mids)
            rows = service.db.execute(
                f"SELECT c.chunk_id, c.content FROM chunks c JOIN meetings m "
                f"ON m.meeting_id=c.meeting_id AND m.ready_version=c.snapshot "
                f"WHERE c.meeting_id IN ({ph})",
                tuple(req_mids),
            ).fetchall()
            terms = [norm(t) for grp in q.get("groups", []) for t in grp]
            rel = [r["chunk_id"] for r in rows if any(t and t in norm(r["content"]) for t in terms)]
            relevant_map[q["id"]] = rel

        # Warm embeddings & reranker once
        warm_scope = frozenset(meetings[k]["meeting_id"] for k in questions[0]["scope"])
        for m in ("bm25", "vector", "hybrid", "rerank"):
            service.search("预热查询", None, 5, allowed_meeting_ids=warm_scope, mode=m)
        report["ranking_basis"] = "workflow_final_retrieval_results"

        # Rotate mode execution order per question to reduce provider prefix-cache bias.
        results_by_mode: dict[str, list[dict[str, Any]]] = {m: [] for m in MODES}
        from meeting_rag.api.provenance import _public_result
        for q_idx, q in enumerate(questions):
            offset = q_idx % len(MODES)
            ordered_modes = MODES[offset:] + MODES[:offset]
            scope_ids = tuple(sorted(meetings[k]["meeting_id"] for k in q["scope"]))
            scope_set = frozenset(scope_ids)
            label = "所选会议：" + "；".join(scope_ids)
            for mode in ordered_modes:
                service.retrieval = mode
                graph = build_real_graph(
                    service, client, initial_top_k=3, max_retries=1,
                    scope_label=label, allowed_meeting_ids=scope_set, selected_meeting_ids=scope_ids,
                )
                u0 = client.usage_snapshot()
                t0 = time.perf_counter()
                state = graph.invoke(
                    {"question": q["question"], "meeting_id": None, "retry_count": 0, "status": "running", "trace": []},
                    {"recursion_limit": 40},
                )
                elapsed_s = round(time.perf_counter() - t0, 3)
                u_delta = usage_diff(u0, client.usage_snapshot())
                # Measure ranking against the ACTUAL final retrieved evidence used by the workflow
                # (so adaptive RAG reflects its real runtime retrieval/escalation, never a stand-in hybrid call).
                final_docs = state.get("retrieval_results") or []
                seen_cids: set[str] = set()
                ranked_ids: list[str] = []
                for doc in final_docs:
                    cid = doc.get("chunk_id")
                    if cid and cid not in seen_cids:
                        seen_cids.add(cid)
                        ranked_ids.append(cid)
                rm = ranking_metrics(ranked_ids, relevant_map[q["id"]], 5) if not q.get("refuse") else None
                pub = _public_result(state)
                ans = pub.get("answer", "") if pub.get("status") == "answered" else ""
                ans_norm = norm(ans)
                facts = [any(norm(t) in ans_norm for t in grp) for grp in q.get("groups", [])]
                checks = state.get("citation_checks") or []
                cand_sup = sum(1 for c in checks if c.get("semantic_support") is True)
                final_claims = pub.get("claims") or []
                final_sup = sum(1 for c in final_claims if c.get("semantic_support") is True)
                rerank_used = any(step.get("retrieval_mode") == "rerank" for step in state.get("trace", []))
                passed = (pub.get("status") == "abstained") if q.get("refuse") else (
                    pub.get("status") == "answered" and all(facts)
                )
                row = {
                    "id": q["id"], "refuse": bool(q.get("refuse")), "status": pub.get("status"),
                    "pass": passed, "facts": facts, "seconds": elapsed_s, "rerank_used": rerank_used,
                    "ranking_5": rm,
                    "candidate_checks_total": len(checks), "candidate_checks_supported": cand_sup,
                    "final_claims_total": len(final_claims), "final_claims_supported": final_sup,
                    "usage": u_delta, "cost_cny": round(cost_cny(u_delta), 6),
                }
                results_by_mode[mode].append(row)
                print(f"[{mode:8s}] {q['id']:3s} pass={str(passed):5s} {elapsed_s:5.2f}s rr={str(rerank_used):5s} "
                      f"final_sup={final_sup}/{len(final_claims)} cost=¥{row['cost_cny']:.5f}", flush=True)
            report["modes"] = results_by_mode
            save()

        for mode in MODES:
            mode_rows = results_by_mode[mode]
            ans_rows = [r for r in mode_rows if not r["refuse"]]
            ref_rows = [r for r in mode_rows if r["refuse"]]
            all_facts = [f for r in ans_rows for f in r["facts"]]
            rec5 = [r["ranking_5"]["recall"] for r in ans_rows if r["ranking_5"] and r["ranking_5"]["recall"] is not None]
            mrr5 = [r["ranking_5"]["mrr"] for r in ans_rows if r["ranking_5"]]
            ndcg5 = [r["ranking_5"]["ndcg"] for r in ans_rows if r["ranking_5"] and r["ranking_5"]["ndcg"] is not None]
            lats = [r["seconds"] for r in mode_rows]
            tot_cand = sum(r["candidate_checks_total"] for r in mode_rows)
            tot_cand_sup = sum(r["candidate_checks_supported"] for r in mode_rows)
            tot_final = sum(r["final_claims_total"] for r in mode_rows)
            tot_final_sup = sum(r["final_claims_supported"] for r in mode_rows)
            tot_cost = sum(r["cost_cny"] for r in mode_rows)
            report["summary"][mode] = {
                "recall_at_5": round(statistics.mean(rec5), 4) if rec5 else 0.0,
                "mrr_at_5": round(statistics.mean(mrr5), 4) if mrr5 else 0.0,
                "ndcg_at_5": round(statistics.mean(ndcg5), 4) if ndcg5 else 0.0,
                "answer_strict_pass": f"{sum(r['pass'] for r in ans_rows)}/{len(ans_rows)}",
                "fact_accuracy": f"{sum(all_facts)}/{len(all_facts)} ({round(sum(all_facts)/max(1,len(all_facts))*100,1)}%)",
                "candidate_check_pass_rate": round(tot_cand_sup / max(1, tot_cand), 4) if tot_cand else 1.0,
                "final_claim_support_rate": round(tot_final_sup / max(1, tot_final), 4) if tot_final else 1.0,
                "refusal_rate": f"{sum(r['pass'] for r in ref_rows)}/{len(ref_rows)}",
                "rerank_trigger_rate": round(sum(r["rerank_used"] for r in mode_rows) / len(mode_rows), 4),
                "mean_seconds": round(statistics.mean(lats), 3),
                "p95_seconds": pct(lats, 0.95),
                "cost_per_100_cny": round(tot_cost / len(mode_rows) * 100, 4),
            }
            save()
            print(f"SUMMARY {mode}: {report['summary'][mode]}", flush=True)
    finally:
        save()
        service.close()
        if cache:
            cache.close()


if __name__ == "__main__":
    main()
