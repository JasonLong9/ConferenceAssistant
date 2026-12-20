"""Ablate real RAG retrieval and verify full workflow usage on recorded meetings."""
import argparse
import json
import re
import statistics
import sys
import time
import unicodedata
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def hit_ranges(docs, ranges):
    return [any(doc.get("start_time") is not None
                and doc["start_time"] < end and doc["end_time"] > start
                for doc in docs) for start, end in ranges]


def usage_cost(usage, input_price, output_price, cache_price):
    # If cached-token details are missing, charge those input tokens at full price.
    if usage["requests"] != usage["reported_requests"]:
        return None
    cached = usage["cached_prompt_tokens"]
    return ((usage["prompt_tokens"] - cached) * input_price + cached * cache_price
            + usage["completion_tokens"] * output_price) / 1_000_000


def main():
    from meeting_rag.chunks import build_chunks
    from meeting_rag.real_agent import ChatClient, build_real_graph
    from meeting_rag.service import RagService
    from meeting_rag.vectors import ChromaIndex, OnnxBGEEmbedding
    from meeting_rag.reranker import OnnxReranker
    from evaluation.metrics import aggregate

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--fixture", type=Path, default=ROOT / "eval_data/p1_rag_recorded_meetings.json")
    parser.add_argument("--reranker", type=Path, default=ROOT / ".rag-reranker-model/bge-reranker-base")
    parser.add_argument("--input-price", type=float, default=.30)
    parser.add_argument("--output-price", type=float, default=1.20)
    parser.add_argument("--cache-price", type=float, default=.015)
    parser.add_argument("--retrieval-only", action="store_true")
    parser.add_argument("--reranker-threads", type=int, default=2)
    parser.add_argument("--modes", nargs="+", choices=("vector", "bm25", "hybrid", "rerank"),
                        default=("vector", "bm25", "hybrid", "rerank"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    load_dotenv(ROOT / ".env")
    data = json.loads(args.fixture.read_text(encoding="utf-8"))
    modes = tuple(dict.fromkeys(args.modes))
    embed = OnnxBGEEmbedding(local_files_only=True)
    reranker = OnnxReranker(args.reranker, threads=args.reranker_threads) if "rerank" in modes else None
    service = RagService(args.output / "chunks.sqlite3", ChromaIndex(args.output / "chroma", embed),
                         reranker=reranker, retrieval="hybrid")
    client = None if args.retrieval_only else ChatClient()
    report = {"model": client.model if client else None, "profile": "SQLite/Chroma, actual BGE ONNX and BGE reranker",
              "price_cny_per_million": {"input": args.input_price, "output": args.output_price, "cached_input": args.cache_price},
              "methods": {mode: [] for mode in modes}, "corpus": [],
              "reranker_threads": args.reranker_threads}

    def persist():
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        all_chunks = {}
        for meeting in data["meetings"]:
            payload = json.loads((ROOT / meeting["report"]).read_text(encoding="utf-8"))
            payload = payload.get("holdout", payload).get("result") or payload.get("result")
            rows = payload["segments"]
            normalized_rows = [{"start_time": row["start"], "end_time": row["end"],
                                "text": row["text"], "speaker_id": row.get("speaker_id") or "Unknown"}
                               for row in rows]
            chunks = build_chunks(meeting["id"], meeting["id"], normalized_rows,
                                  max_chars=500, max_pause_seconds=3, max_span_seconds=24)
            service.ingest_chunks(chunks)
            all_chunks[meeting["id"]] = [dict(chunk.metadata(), content=chunk.content) for chunk in chunks]
            report["corpus"].append({"meeting": meeting["id"], "chunks": len(chunks),
                                     "duration": meeting["seconds"]})
        # Warm the model and snapshot cache once per mode/meeting. No result
        # cache is enabled; the same question sequence is measured in rotation.
        for mode in modes:
            for meeting in data["meetings"]:
                service.search("会议讨论内容", meeting["id"], 5, mode=mode)
        for index, q in enumerate(data["questions"]):
            relevant = [doc["chunk_id"] for doc in all_chunks[q["meeting"]]
                        if any(hit_ranges([doc], q["ranges"]))]
            offset = index % len(modes)
            for mode in modes[offset:] + modes[:offset]:
                start = time.perf_counter()
                docs = service.search(q["question"], q["meeting"], 5, mode=mode)
                elapsed = (time.perf_counter() - start) * 1000
                row = {"id": q["id"], "category": q["meeting"],
                       "expected_behavior": "refuse" if q.get("refuse") else "answer",
                       "relevant_chunk_ids": relevant, "ranked_ids": [doc["chunk_id"] for doc in docs],
                       "retrieval_ms": round(elapsed, 3), "range_coverage": hit_ranges(docs, q["ranges"])}
                if client:
                    # Keep the same LangGraph/evidence/generation/semantic
                    # stages for each method. No minutes shortcut or related
                    # note augmentation, which would obscure the ablation.
                    service.retrieval = mode
                    graph = build_real_graph(service, client, scope_label=q["meeting"])
                    before = client.usage_snapshot()
                    start = time.perf_counter()
                    result = graph.invoke({"question": q["question"], "meeting_id": q["meeting"],
                                           "status": "running", "retry_count": 0, "trace": []},
                                          {"recursion_limit": 40})
                    row["answer_ms"] = round((time.perf_counter() - start) * 1000, 3)
                    after = client.usage_snapshot()
                    usage = {key: after[key] - before[key] for key in before}
                    answer = result.get("answer", "") if result.get("status") == "answered" else ""
                    text = normalized(re.sub(r"\[[^\]]+\]", "", answer))
                    facts = [any(normalized(option) in text for option in alternatives) for alternatives in q["facts"]]
                    row.update(status=result.get("status"), answer=answer, fact_hits=facts,
                               success=(result.get("status") == "abstained" if q.get("refuse")
                                        else result.get("status") == "answered" and all(facts)),
                               usage=usage, estimated_cost_cny=usage_cost(usage, args.input_price,
                                                                          args.output_price, args.cache_price),
                               citation_checks=result.get("citation_checks", []))
                report["methods"][mode].append(row)
                print(q["id"], mode, row.get("success", ""), row["retrieval_ms"], row.get("answer_ms", ""), flush=True)
                persist()
        summaries = {}
        for mode, rows in report["methods"].items():
            summary = aggregate(rows, k=5)
            summary["mean_retrieval_ms"] = statistics.mean(row["retrieval_ms"] for row in rows)
            summary["median_retrieval_ms"] = statistics.median(row["retrieval_ms"] for row in rows)
            summary["p95_retrieval_ms"] = sorted(row["retrieval_ms"] for row in rows)[max(0, int(.95 * len(rows) + .9999) - 1)]
            if client:
                summary["answer_keyword_or_refusal_success"] = sum(row["success"] for row in rows)
                summary["mean_answer_ms"] = statistics.mean(row["answer_ms"] for row in rows)
                summary["p95_answer_ms"] = sorted(row["answer_ms"] for row in rows)[max(0, int(.95 * len(rows) + .9999) - 1)]
                summary["usage"] = {key: sum(row["usage"][key] for row in rows) for key in rows[0]["usage"]}
                costs = [row["estimated_cost_cny"] for row in rows]
                summary["estimated_cost_cny"] = sum(costs) if all(cost is not None for cost in costs) else None
            summaries[mode] = summary
        report["summary"] = summaries
        persist()
    finally:
        service.close()


if __name__ == "__main__":
    main()
