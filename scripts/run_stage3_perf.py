"""Stage 3 P1 real performance, RAG ablation, fault injection, and cost benchmark.

Runs against the real local production stack (MySQL, Milvus, Redis, 8090 API,
GPU Worker, local BGE ONNX embedding & reranker, and real Xing4.1-Preview).
Restores stopped containers and disables temporary auth accounts in finally blocks.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import statistics
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pymysql
import requests
from dotenv import load_dotenv
from opencc import OpenCC

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_SIMPLIFY = OpenCC("t2s")


def norm(text: str) -> str:
    return "".join(c for c in _SIMPLIFY.convert(unicodedata.normalize("NFKC", text or "")).casefold() if c.isalnum())


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = max(0, min(len(s) - 1, int(p * len(s) + 0.9999) - 1))
    return round(s[idx], 2)


def summarize_lats(lats_ms: list[float], ok_count: int, total_count: int, wall_seconds: float, errors: dict[str, int]):
    return {
        "total_requests": total_count,
        "ok": ok_count,
        "failed": total_count - ok_count,
        "error_rate_pct": round((total_count - ok_count) * 100 / max(1, total_count), 2),
        "wall_seconds": round(wall_seconds, 2),
        "qps": round(total_count / max(1e-6, wall_seconds), 2),
        "mean_ms": round(statistics.mean(lats_ms), 2) if lats_ms else 0.0,
        "p50_ms": pct(lats_ms, 0.50),
        "p95_ms": pct(lats_ms, 0.95),
        "p99_ms": pct(lats_ms, 0.99),
        "max_ms": round(max(lats_ms), 2) if lats_ms else 0.0,
        "errors": errors,
    }


def mysql_conn_stats(dsn: str) -> dict[str, int]:
    u = urlparse(dsn)
    conn = pymysql.connect(host=u.hostname, port=u.port or 3306, user=u.username,
                           password=u.password, database=u.path.lstrip("/"), connect_timeout=3)
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW STATUS LIKE 'Threads_connected'")
            tc = int(cur.fetchone()[1])
            cur.execute("SHOW STATUS LIKE 'Max_used_connections'")
            muc = int(cur.fetchone()[1])
            cur.execute("SHOW VARIABLES LIKE 'max_connections'")
            mc = int(cur.fetchone()[1])
            return {"threads_connected": tc, "max_used_connections": muc, "max_connections": mc}
    finally:
        conn.close()


async def run_load_scenario(base: str, method: str, path: str, *, headers: dict[str, str],
                            concurrency: int, duration_seconds: float, json_body=None, timeout: float = 30.0,
                            dsn: str | None = None, once_per_user: bool = False):
    lats: list[float] = []
    errors: dict[str, int] = {}
    ok = 0
    total = 0
    peak_conns = 0
    stop_event = asyncio.Event()
    limits = httpx.Limits(max_connections=max(20, concurrency + 10), max_keepalive_connections=max(20, concurrency))

    async def monitor_mysql():
        nonlocal peak_conns
        while not stop_event.is_set():
            try:
                st = await asyncio.to_thread(mysql_conn_stats, dsn)
                peak_conns = max(peak_conns, st["threads_connected"])
            except Exception:
                pass
            await asyncio.sleep(0.25)

    deadline = time.monotonic() + duration_seconds
    async with httpx.AsyncClient(base_url=base, timeout=timeout, limits=limits) as client:
        mon = asyncio.create_task(monitor_mysql()) if dsn else None

        async def worker():
            nonlocal ok, total
            while True:
                t0 = time.perf_counter()
                try:
                    resp = await client.request(method, path, headers=headers, json=json_body)
                    dt = (time.perf_counter() - t0) * 1000
                    total += 1
                    lats.append(dt)
                    if resp.status_code == 200:
                        ok += 1
                    else:
                        key = f"HTTP_{resp.status_code}"
                        errors[key] = errors.get(key, 0) + 1
                except Exception as exc:
                    dt = (time.perf_counter() - t0) * 1000
                    total += 1
                    lats.append(dt)
                    key = type(exc).__name__
                    errors[key] = errors.get(key, 0) + 1
                if once_per_user or time.monotonic() >= deadline:
                    break

        t_start = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(concurrency)))
        wall = time.perf_counter() - t_start
        stop_event.set()
        if mon:
            await asyncio.gather(mon, return_exceptions=True)

    res = summarize_lats(lats, ok, total, wall, errors)
    res["concurrency"] = concurrency
    if dsn:
        res["peak_mysql_threads_connected"] = peak_conns
    return res


def docker_cmd(*args: str, timeout: int = 90) -> tuple[int, str]:
    proc = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def wait_container_healthy(name: str, timeout: int = 120) -> float:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        rc, out = docker_cmd("inspect", "-f", "{{.State.Health.Status}}", name, timeout=10)
        if rc == 0 and out.strip() == "healthy":
            return round(time.perf_counter() - t0, 2)
        time.sleep(1.5)
    raise TimeoutError(f"Container {name} did not become healthy within {timeout}s")


def sample_vram() -> dict[str, Any]:
    proc = subprocess.run(
        ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,memory.free,utilization.gpu", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=5,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"available": False}
    parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
    return {
        "available": True,
        "name": parts[0],
        "used_mib": float(parts[1]),
        "total_mib": float(parts[2]),
        "free_mib": float(parts[3]),
        "util_pct": float(parts[4]),
    }


def run_rag_ablation(service, v3_manifest, v3_meetings) -> dict[str, Any]:
    """Compare vector, bm25, hybrid, and rerank retrieval on all 20 positive Benchmark V3 questions."""
    positives = [q for q in v3_manifest["qa_questions"] if not q.get("refuse")]
    modes = ("vector", "bm25", "hybrid", "rerank")
    out: dict[str, Any] = {"questions": len(positives), "modes": {}}

    # Warm BGE & reranker once so measurements reflect steady-state latency
    sample_mids = frozenset(v3_meetings[k]["meeting_id"] for k in positives[0]["scope"])
    for mode in modes:
        service.search("预热查询", None, 5, allowed_meeting_ids=sample_mids, mode=mode)

    for mode in modes:
        lats: list[float] = []
        fact_hits = 0
        fact_total = 0
        src_hits = 0
        src_total = 0
        mrr_sum = 0.0
        full_q_hits = 0
        for q in positives:
            scope = frozenset(v3_meetings[k]["meeting_id"] for k in q["scope"])
            req_mids = {v3_meetings[k]["meeting_id"] for k in q.get("sources", [])}
            t0 = time.perf_counter()
            docs = service.search(q["question"], None, 8, allowed_meeting_ids=scope, mode=mode)
            lats.append((time.perf_counter() - t0) * 1000)

            combined = norm("\n".join(d["content"] for d in docs))
            hits = [any(norm(term) in combined for term in grp) for grp in q.get("groups", [])]
            fact_hits += sum(hits)
            fact_total += len(hits)
            found_mids = {d["meeting_id"] for d in docs}
            s_ok = sum(1 for m in req_mids if m in found_mids)
            src_hits += s_ok
            src_total += len(req_mids)
            if hits and all(hits) and req_mids <= found_mids:
                full_q_hits += 1
            # Reciprocal rank of first chunk from any required meeting
            rr = 0.0
            for idx, d in enumerate(docs, 1):
                if d["meeting_id"] in req_mids:
                    rr = 1.0 / idx
                    break
            mrr_sum += rr

        out["modes"][mode] = {
            "top_k": 8,
            "full_context_coverage": f"{full_q_hits}/{len(positives)}",
            "full_context_coverage_rate": round(full_q_hits / max(1, len(positives)), 4),
            "fact_recall": f"{fact_hits}/{fact_total}",
            "fact_recall_rate": round(fact_hits / max(1, fact_total), 4),
            "required_meeting_hit": f"{src_hits}/{src_total}",
            "mrr_first_source": round(mrr_sum / max(1, len(positives)), 4),
            "mean_ms": round(statistics.mean(lats), 2),
            "p50_ms": pct(lats, 0.50),
            "p95_ms": pct(lats, 0.95),
            "p99_ms": pct(lats, 0.99),
        }
        print(f"ABLATION {mode:6s} full={full_q_hits}/{len(positives)} facts={fact_hits}/{fact_total} "
              f"mrr={out['modes'][mode]['mrr_first_source']} p50={out['modes'][mode]['p50_ms']}ms p95={out['modes'][mode]['p95_ms']}ms",
              flush=True)
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--base", default="http://127.0.0.1:8090")
    parser.add_argument("--skip-faults", action="store_true")
    parser.add_argument("--skip-gpu-asr", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    load_dotenv(ROOT / ".env", override=False)

    dsn = os.environ["CONFERENCE_MYSQL_DSN"]
    milvus_uri = os.environ["CONFERENCE_MILVUS_URI"]
    milvus_ns = os.environ["CONFERENCE_MILVUS_NAMESPACE"]
    redis_url = os.getenv("CONFERENCE_REDIS_URL", "").strip()
    reranker_dir = os.getenv("CONFERENCE_RERANKER_MODEL", "").strip()

    from meeting_rag.auth import AuthStore
    from meeting_rag.real_agent import open_production_service
    from meeting_rag.reranker import OnnxReranker
    from meeting_rag.search_cache import RedisSearchCache
    from meeting_rag.observability import METRICS

    v3_manifest = json.loads((ROOT / "eval_data/benchmark_v3.json").read_text("utf-8"))
    v3_baseline = json.loads((ROOT / ".tmp/benchmark-v3/baseline/report.json").read_text("utf-8"))
    v3_meetings = v3_baseline["meetings"]

    report: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "environment": {
            "gpu_idle": sample_vram(),
            "mysql_initial": mysql_conn_stats(dsn),
        },
        "ablation": {},
        "load_tests": {},
        "fault_injection": {},
        "gpu_and_cost": {},
    }

    def save():
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")

    # Ensure API is ready
    assert requests.get(args.base + "/app/", timeout=5).status_code == 200, "API not healthy"
    auth = AuthStore(dsn, os.environ["CONFERENCE_JWT_SECRET"], ttl=3600)
    suffix = secrets.token_hex(4)
    username, password = f"perf-{suffix}", secrets.token_urlsafe(32)
    auth.set_user(username, password, ["operator"], [])

    cache = RedisSearchCache.from_url(redis_url) if redis_url else None
    reranker = OnnxReranker(reranker_dir, threads=4) if reranker_dir else None
    service = open_production_service(
        ".rag-milvus", search_cache=cache, retrieval="adaptive", reranker=reranker,
        milvus_uri=milvus_uri, milvus_namespace=milvus_ns,
        milvus_token=os.getenv("CONFERENCE_MILVUS_TOKEN"), mysql_dsn=dsn,
    )

    try:
        # Data scale snapshot
        report["environment"]["ready_meetings"] = service.db.execute(
            "SELECT COUNT(*) FROM meetings WHERE ready_version IS NOT NULL"
        ).fetchone()[0]
        report["environment"]["chunks"] = service.db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]

        # Login token for HTTP load tests
        login = requests.post(args.base + "/api/auth/login", json={"username": username, "password": password}, timeout=15)
        login.raise_for_status()
        headers = {"Authorization": "Bearer " + login.json()["access_token"]}

        # 1. Benchmark V3 RAG Ablation (vector / bm25 / hybrid / rerank on real live index)
        print("=== [1/4] Benchmark V3 RAG Ablation ===", flush=True)
        report["ablation"] = run_rag_ablation(service, v3_manifest, v3_meetings)
        save()

        # 2. 100-Concurrent-User Load Tests
        print("=== [2/4] Load Tests (100 concurrent users) ===", flush=True)
        overview_mid = v3_meetings["aishell_clothing"]["meeting_id"]
        report["load_tests"]["mode_100u_15s"] = asyncio.run(run_load_scenario(
            args.base, "GET", "/api/agent/mode", headers=headers, concurrency=100, duration_seconds=15, dsn=dsn
        ))
        print("  mode_100u:", report["load_tests"]["mode_100u_15s"], flush=True)

        report["load_tests"]["meetings_page_100u_15s"] = asyncio.run(run_load_scenario(
            args.base, "GET", "/api/agent/meetings/page?limit=20&archived=false", headers=headers,
            concurrency=100, duration_seconds=15, dsn=dsn
        ))
        print("  meetings_page_100u:", report["load_tests"]["meetings_page_100u_15s"], flush=True)

        report["load_tests"]["overview_ask_100u_1shot"] = asyncio.run(run_load_scenario(
            args.base, "POST", "/api/agent/ask", headers=headers, concurrency=100, duration_seconds=30,
            json_body={"meeting_id": overview_mid, "question": "总结会议的核心内容"},
            timeout=60, dsn=dsn, once_per_user=True,
        ))
        print("  overview_ask_100u:", report["load_tests"]["overview_ask_100u_1shot"], flush=True)

        # Bounded real LLM RAG burst (10 concurrent users) so we measure real latency/rate limits responsibly
        v3_rag_scope = [v3_meetings[k]["meeting_id"] for k in ("v3_harbor1", "v3_harbor2", "v3_harbor3", "v3_south")]
        report["load_tests"]["real_llm_rag_10u_1shot"] = asyncio.run(run_load_scenario(
            args.base, "POST", "/api/agent/ask", headers=headers, concurrency=10, duration_seconds=90,
            json_body={"meeting_ids": v3_rag_scope, "question": "星港项目最新正式预算和上线日期分别是多少？"},
            timeout=90, dsn=dsn, once_per_user=True,
        ))
        print("  real_llm_rag_10u:", report["load_tests"]["real_llm_rag_10u_1shot"], flush=True)

        # Direct Redis cache hit vs cold benchmark
        warm_lats, cold_lats = [], []
        q_scope = frozenset(v3_rag_scope)
        for i in range(10):
            t0 = time.perf_counter()
            service.search(f"星港数据中心设备采购预算测试{i}", None, 5, allowed_meeting_ids=q_scope, mode="vector")
            cold_lats.append((time.perf_counter() - t0) * 1000)
        for i in range(20):
            t0 = time.perf_counter()
            service.search(f"星港数据中心设备采购预算测试{i % 10}", None, 5, allowed_meeting_ids=q_scope, mode="vector")
            warm_lats.append((time.perf_counter() - t0) * 1000)
        report["load_tests"]["redis_cache_effect"] = {
            "cold_mean_ms": round(statistics.mean(cold_lats), 2),
            "warm_mean_ms": round(statistics.mean(warm_lats), 2),
            "speedup_pct": round((1 - statistics.mean(warm_lats) / max(1e-6, statistics.mean(cold_lats))) * 100, 1),
        }
        print("  redis_cache_effect:", report["load_tests"]["redis_cache_effect"], flush=True)
        save()

        # 3. Controlled Fault Injection (Redis down -> graceful fallback; Milvus down -> fail-closed & recovery)
        if not args.skip_faults:
            print("=== [3/4] Controlled Fault Injection ===", flush=True)
            # 3a. Redis
            redis_name = "conferenceassistant-redis-redis-1"
            before_deg = METRICS.snapshot_counts().get("ca_redis_degrade_total", 0)
            docker_cmd("stop", redis_name)
            try:
                t0 = time.perf_counter()
                docs = service.search("星港数据中心预算", None, 5, allowed_meeting_ids=q_scope, mode="hybrid")
                dt_down = round((time.perf_counter() - t0) * 1000, 2)
                after_deg = METRICS.snapshot_counts().get("ca_redis_degrade_total", 0)
                api_resp = requests.get(args.base + "/api/agent/meetings/page?limit=5", headers=headers, timeout=10)
                report["fault_injection"]["redis_down"] = {
                    "hybrid_search_ok": len(docs) > 0,
                    "hybrid_search_hits": len(docs),
                    "hybrid_search_ms": dt_down,
                    "degrade_counter_delta": after_deg - before_deg,
                    "api_meetings_page_status": api_resp.status_code,
                }
            finally:
                t_rec = time.perf_counter()
                docker_cmd("start", redis_name)
                wait_container_healthy(redis_name)
                report["fault_injection"]["redis_down"]["recovery_seconds"] = round(time.perf_counter() - t_rec, 2)
            print("  redis_down:", report["fault_injection"]["redis_down"], flush=True)

            # 3b. Milvus
            milvus_name = "conferenceassistant-milvus-milvus-1"
            docker_cmd("stop", milvus_name)
            try:
                t0 = time.perf_counter()
                try:
                    service.search("未缓存的Milvus故障探针查询987654", None, 5, allowed_meeting_ids=q_scope, mode="hybrid")
                    milvus_err = None
                except Exception as exc:
                    milvus_err = f"{type(exc).__name__}"
                milvus_fail_ms = round((time.perf_counter() - t0) * 1000, 2)
                # Verify BM25 still works while Milvus is down!
                t1 = time.perf_counter()
                bm25_docs = service.search("星港预算", None, 5, allowed_meeting_ids=q_scope, mode="bm25")
                bm25_ms = round((time.perf_counter() - t1) * 1000, 2)
                # Verify API overview (minutes shortcut) still works!
                ov_resp = requests.post(args.base + "/api/agent/ask", headers=headers,
                                        json={"meeting_id": overview_mid, "question": "总结会议的核心内容"}, timeout=15)
                report["fault_injection"]["milvus_down"] = {
                    "hybrid_error": milvus_err,
                    "hybrid_fail_ms": milvus_fail_ms,
                    "bm25_still_works": len(bm25_docs) > 0,
                    "bm25_ms": bm25_ms,
                    "overview_ask_status": ov_resp.status_code,
                }
            finally:
                t_rec = time.perf_counter()
                docker_cmd("start", milvus_name)
                wait_container_healthy(milvus_name)
                # Wait until actual vector search succeeds again
                rec_ok = False
                for _ in range(30):
                    try:
                        # Reopen connection cleanly after Milvus restart
                        service.index.search("恢复检查", list(service._ready_snapshots(None, q_scope)), 1)
                        rec_ok = True
                        break
                    except Exception:
                        time.sleep(1.0)
                report["fault_injection"]["milvus_down"]["recovery_seconds"] = round(time.perf_counter() - t_rec, 2)
                report["fault_injection"]["milvus_down"]["vector_recovered"] = rec_ok
            print("  milvus_down:", report["fault_injection"]["milvus_down"], flush=True)
            save()

        # 4. Real GPU VRAM Peak during ASR + 1-Hour Real Meeting Cost Breakdown
        print("=== [4/4] GPU VRAM Peak & 1-Hour Meeting Cost ===", flush=True)
        cost_rows = []
        for key in ("aishell_fresh", "aishell_bakery", "aishell_daily"):
            spec = v3_manifest["audio_meetings"][key]
            m_info = v3_meetings[key]
            min_info = v3_baseline["minutes"][key]
            dur = spec["duration_seconds"]
            total_proc = m_info.get("total_seconds", 0.0)
            rtf = round(total_proc / dur, 4) if dur else 0.0
            cost_rows.append({
                "meeting": key,
                "duration_seconds": dur,
                "upload_to_ready_seconds": total_proc,
                "rtf_end_to_end": rtf,
                "minutes_llm_cost_cny": min_info["estimated_cost_cny"],
                "minutes_prompt_tokens": min_info["usage"]["prompt_tokens"],
                "minutes_completion_tokens": min_info["usage"]["completion_tokens"],
            })
        for key in ("aishell_clothing", "taipei_agenda"):
            spec = v3_manifest["audio_meetings"][key]
            min_info = v3_baseline["minutes"][key]
            cost_rows.append({
                "meeting": key,
                "duration_seconds": spec["duration_seconds"],
                "minutes_seconds": min_info["seconds"],
                "minutes_llm_cost_cny": min_info["estimated_cost_cny"],
                "minutes_prompt_tokens": min_info["usage"]["prompt_tokens"],
                "minutes_completion_tokens": min_info["usage"]["completion_tokens"],
            })

        vram_samples = [sample_vram()]
        if not args.skip_gpu_asr:
            peak_stop = threading.Event()
            def poll_vram():
                while not peak_stop.is_set():
                    s = sample_vram()
                    if s.get("available"):
                        vram_samples.append(s)
                    time.sleep(0.5)
            poller = threading.Thread(target=poll_vram, daemon=True)
            poller.start()
            # Trigger real GPU ASR + diarization on a real 66s public parliament clip
            wav = ROOT / ".tmp/benchmark-v3/audio/daily.wav"
            tmp_mid = f"Stage3VRAMProbe-{suffix}"
            try:
                with wav.open("rb") as fh:
                    up = requests.post(args.base + "/api/process/upload", headers=headers,
                                       data={"meeting_id": tmp_mid}, files={"file": ("daily.wav", fh)}, timeout=60)
                up.raise_for_status()
                tid = up.json()["task_id"]
                t0 = time.perf_counter()
                while time.perf_counter() - t0 < 240:
                    st = requests.get(args.base + f"/api/process/tasks/{tid}", headers=headers, timeout=15).json()
                    if st["status"] in ("succeeded", "failed"):
                        break
                    time.sleep(1.0)
                elapsed_probe = round(time.perf_counter() - t0, 2)
                report["gpu_and_cost"]["vram_probe"] = {
                    "audio_seconds": 296.0,
                    "processing_seconds": elapsed_probe,
                    "rtf": round(elapsed_probe / 296.0, 4),
                    "status": st["status"],
                }
            finally:
                peak_stop.set()
                poller.join(timeout=3)
                # Clean up temporary probe meeting so DB stays clean
                requests.delete(args.base + f"/api/agent/meetings/{tmp_mid}", headers=headers, timeout=20)
        peak_used = max((s["used_mib"] for s in vram_samples if s.get("available")), default=0.0)
        total_vram = max((s["total_mib"] for s in vram_samples if s.get("available")), default=0.0)
        peak_util = max((s["util_pct"] for s in vram_samples if s.get("available")), default=0.0)
        report["gpu_and_cost"]["vram_peak_mib"] = peak_used
        report["gpu_and_cost"]["vram_total_mib"] = total_vram
        report["gpu_and_cost"]["gpu_peak_util_pct"] = peak_util
        report["gpu_and_cost"]["vram_samples_count"] = len(vram_samples)
        report["gpu_and_cost"]["measured_meetings"] = cost_rows

        # Scrape /metrics snapshot
        m_resp = requests.get(args.base + "/metrics", timeout=10)
        report["metrics_endpoint_status"] = m_resp.status_code
        report["metrics_sample_lines"] = len(m_resp.text.splitlines()) if m_resp.status_code == 200 else 0
        save()
        print("Stage 3 perf complete!", json.dumps(report["gpu_and_cost"].get("vram_probe"), ensure_ascii=False), flush=True)
    finally:
        save()
        service.close()
        if cache:
            cache.close()
        auth.disable(username)


if __name__ == "__main__":
    main()
