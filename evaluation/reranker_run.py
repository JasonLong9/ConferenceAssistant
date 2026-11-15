"""Paired offline RRF versus RRF + local reranker experiment. No online changes."""
from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from evaluation.metrics import aggregate, ranking_metrics
from evaluation.schema import load_corpus, read_questions, validate_questions
from meeting_rag.chunks import MeetingChunk
from meeting_rag.corpus import file_hash, fingerprint
from meeting_rag.hybrid import rrf_fuse
from meeting_rag.reranker import INPUT_VERSION, OnnxReranker, rerank


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def latency(values):
    values = sorted(values)
    if not values:
        return {"count": 0, "mean_ms": None, "p50_ms": None, "p95_ms": None}
    def percentile(p):
        position = (len(values) - 1) * p
        lower = int(position)
        upper = min(lower + 1, len(values) - 1)
        return values[lower] + (values[upper] - values[lower]) * (position - lower)
    return {"count": len(values), "mean_ms": statistics.mean(values),
            "p50_ms": percentile(.5), "p95_ms": percentile(.95)}


def validate_inputs(manifest, chunks, questions, vector, bm25, hybrid, questions_sha):
    """Reject mismatched experiments before any model is loaded or scored."""
    validation = validate_questions(questions, manifest, chunks, require_reviewed=True)
    if not validation["formal_ready"]:
        raise ValueError("questions failed strict validation: " + "; ".join(validation["errors"]))
    ids = [q["id"] for q in questions]
    by_id = {c["chunk_id"]: c for c in chunks}
    for name, result in (("vector", vector), ("bm25", bm25), ("rrf", hybrid)):
        if result["corpus_fingerprint"] != manifest["corpus_fingerprint"] or result["questions_sha256"] != questions_sha:
            raise ValueError(f"{name} corpus/questions fingerprint mismatch")
        if result.get("errors") or result["question_count"] != len(ids):
            raise ValueError(f"{name} failed/incomplete experiment")
        if [q["id"] for q in result["questions"]] != ids:
            raise ValueError(f"{name} question IDs differ")
        for question, row in zip(questions, result["questions"]):
            for key in ("meeting_id", "category", "expected_behavior", "relevant_chunk_ids"):
                if row[key] != question[key]:
                    raise ValueError(f"{name} {question['id']} {key} mismatch")
            ranked = row["ranked"]
            ranked_ids = [d["chunk_id"] for d in ranked]
            if len(set(ranked_ids)) != len(ranked_ids) or ranked_ids != row["ranked_ids"]:
                raise ValueError(f"{name} duplicate or inconsistent candidate IDs")
            for rank, item in enumerate(ranked, 1):
                source = by_id.get(item["chunk_id"])
                if source is None or (question["meeting_id"] is not None and source["meeting_id"] != question["meeting_id"]):
                    raise ValueError(f"{name} unknown or cross-meeting candidate")
                for key in MeetingChunk.__dataclass_fields__:
                    if key in item and item[key] != source.get(key):
                        raise ValueError(f"{name} candidate {key} differs from frozen corpus")
                # Vector baseline stores position instead of rank; BM25 must store rank.
                if item.get("rank", rank) != rank or (name == "bm25" and "rank" not in item):
                    raise ValueError(f"{name} candidate rank mismatch")
                score_key = {"vector": "distance", "bm25": "bm25_score", "rrf": "rrf_score"}[name]
                if not math.isfinite(float(item[score_key])):
                    raise ValueError(f"{name} nonfinite candidate score")
    if hybrid["vector_index_fingerprint"] != vector["index_fingerprint"] or hybrid["bm25_index_fingerprint"] != bm25["index_fingerprint"]:
        raise ValueError("RRF parent index fingerprint mismatch")
    if hybrid["rrf"].get("source") != "rank_only":
        raise ValueError("expected rank-only RRF")
    for question, v, b, h in zip(questions, vector["questions"], bm25["questions"], hybrid["questions"]):
        fused = fuse(v, b, chunks, hybrid["rrf"]["rrf_k"], question["meeting_id"])
        if [d["chunk_id"] for d in fused] != h["ranked_ids"]:
            raise ValueError("replayed RRF IDs differ from saved baseline; regenerate RRF into a new output directory (historical vector ranks may be missing)")
        if any(not math.isclose(a["rrf_score"], c["rrf_score"], rel_tol=1e-12, abs_tol=1e-12)
               for a, c in zip(fused, h["ranked"])):
            raise ValueError("replayed RRF scores differ from saved baseline; regenerate RRF into a new output directory (historical vector ranks may be missing)")


def fuse(vector_row, bm25_row, chunks, rrf_k, meeting_id):
    vector = [dict(d, rank=i) for i, d in enumerate(vector_row["ranked"], 1)]
    return rrf_fuse(vector, bm25_row["ranked"], chunks, rrf_k=rrf_k, meeting_id=meeting_id)


def metrics_row(question, ranked):
    ids = [d["chunk_id"] for d in ranked]
    ks = (1, 2, 3, 5) if question["meeting_id"] is None else (1, 2, 3)
    return {**{k: question[k] for k in ("id", "category", "meeting_id", "expected_behavior", "relevant_chunk_ids")},
            "ranked_ids": ids, "ranked": ranked,
            "metrics": {str(k): ranking_metrics(ids, question["relevant_chunk_ids"], k)
                        if question["expected_behavior"] == "answer" else None for k in ks}}


def summarize(rows):
    return {**{str(k): aggregate(rows, k=k) for k in (1, 2, 3)},
            "5": aggregate([r for r in rows if r["meeting_id"] is None], k=5)}


def evaluate(chunks, questions, vector, bm25, hybrid, scorer, *, candidate_depth=5,
             repeats=5, warmups=1, mode="content"):
    if candidate_depth < 1 or repeats < 1 or warmups < 0 or mode not in {"content", "metadata"}:
        raise ValueError("invalid experiment configuration")
    by_id = {c["chunk_id"]: c for c in chunks}
    def candidates_for(q, v, b):
        fused = fuse(v, b, chunks, hybrid["rrf"]["rrf_k"], q["meeting_id"])
        # Always score authoritative full-text corpus rows, never result-file text.
        return [dict(by_id[d["chunk_id"]], **{k: d[k] for k in ("rank", "rrf_score", "vector_rank", "bm25_rank")})
                for d in fused[:candidate_depth]]
    first = candidates_for(questions[0], vector["questions"][0], bm25["questions"][0])
    started = time.perf_counter()
    rerank(questions[0]["question"], first, scorer, mode=mode)
    first_ms = (time.perf_counter() - started) * 1000
    for _ in range(warmups):
        rerank(questions[0]["question"], first, scorer, mode=mode)
    rows, before_rows, after_rows = [], [], []
    for q, v, b in zip(questions, vector["questions"], bm25["questions"]):
        fusion_times, rerank_times, totals, orders = [], [], [], []
        for _ in range(repeats):
            start = time.perf_counter()
            candidates = candidates_for(q, v, b)
            fused_at = time.perf_counter()
            ranked = rerank(q["question"], candidates, scorer, mode=mode)
            done = time.perf_counter()
            fusion_times.append((fused_at - start) * 1000)
            rerank_times.append((done - fused_at) * 1000)
            totals.append((done - start) * 1000)
            orders.append([d["chunk_id"] for d in ranked])
        if any(order != orders[0] for order in orders):
            raise ValueError(f"nondeterministic reranker order for {q['id']}")
        before, after = metrics_row(q, candidates), metrics_row(q, ranked)
        before_rows.append(before); after_rows.append(after)
        deltas = {k: {m: after["metrics"][k][m] - values[m] for m in values}
                  if values is not None else None for k, values in before["metrics"].items()}
        rows.append({"id": q["id"], "question": q["question"], "candidate_count": len(candidates),
                     "before": before, "after": after, "metric_deltas": deltas,
                     "latency": {"rrf_ms": fusion_times, "reranker_ms": rerank_times, "rrf_plus_reranker_ms": totals},
                     "ranking_stable_across_repeats": True})
    before_summary, after_summary = summarize(before_rows), summarize(after_rows)
    deltas = {k: {m: after_summary[k][m] - before_summary[k][m]
                  if before_summary[k][m] is not None else None
                  for m in ("hit_at_k", "recall_at_k", "mrr_at_k")} for k in before_summary}
    return {"questions": rows, "summary": {"rrf": before_summary, "reranked": after_summary, "deltas": deltas},
            "timing": {"first_inference_ms": first_ms,
                       **{key: latency([t for row in rows for t in row["latency"][key]])
                          for key in ("rrf_ms", "reranker_ms", "rrf_plus_reranker_ms")}},
            "refusal_question_ids": [q["id"] for q in questions if q["expected_behavior"] == "refuse"]}


def render_report(result):
    def fmt(value):
        return "N/A" if value is None else f"{value:.4f}"
    lines = ["# Offline RRF + Reranker", "", f"Model fingerprint: `{result['model']['fingerprint']}`",
             f"Input mode: `{result['configuration']['input_mode']}`; candidates: {result['configuration']['candidate_depth']}",
             "", "| K | RRF Hit | Reranked Hit | RRF Recall | Reranked Recall | RRF MRR | Reranked MRR |",
             "|---|---|---|---|---|---|---|"]
    for k, before in result["summary"]["rrf"].items():
        after = result["summary"]["reranked"][k]
        values = [d[m] for m in ("hit_at_k", "recall_at_k", "mrr_at_k") for d in (before, after)]
        lines.append(f"| {k} | " + " | ".join(map(fmt, values)) + " |")
    lines += ["", "K=5 includes global-scope questions only. Refusal questions are excluded from positive metrics.",
              "", "| Stage | Samples | Mean ms | P50 ms | P95 ms |", "|---|---|---|---|---|"]
    for key in ("rrf_ms", "reranker_ms", "rrf_plus_reranker_ms"):
        stats = result["timing"][key]
        lines.append(f"| {key} | {stats['count']} | {fmt(stats['mean_ms'])} | {fmt(stats['p50_ms'])} | {fmt(stats['p95_ms'])} |")
    lines += ["", f"Model load: {fmt(result['timing']['model_load_ms'])} ms; first inference: {fmt(result['timing']['first_inference_ms'])} ms.",
              "", "| Question | Delta Hit@1 | Delta Recall@1 | Delta MRR@3 |", "|---|---|---|---|"]
    for row in result["questions"]:
        d1, d3 = row["metric_deltas"]["1"], row["metric_deltas"]["3"]
        values = [d1["hit"], d1["recall"], d3["mrr"]] if d1 is not None else [None] * 3
        lines.append(f"| {row['id']} | " + " | ".join(map(fmt, values)) + " |")
    lines += ["", "## Interpretation limits", ""] + ["- " + s for s in result["limitations"]]
    return "\n".join(lines) + "\n"


def run(output_dir, corpus_dir, questions_path, vector_path, bm25_path, hybrid_path,
        model_dir, *, candidate_depth=5, repeats=5, warmups=1, mode="content",
        batch_size=4, max_length=512, threads=2):
    output = Path(output_dir).resolve()
    if output.exists():
        raise FileExistsError("experiment output already exists; choose a new directory")
    source_paths = [Path(p).resolve() for p in (corpus_dir, questions_path, vector_path, bm25_path, hybrid_path, model_dir)]
    # Do not publish into a source directory or rename an ancestor of any input.
    for source in source_paths:
        protected = source if source.is_dir() else source.parent
        if output == protected or output in protected.parents or protected in output.parents:
            raise ValueError("experiment output overlaps an input directory")
    manifest, chunks = load_corpus(corpus_dir)
    questions = read_questions(questions_path)
    vector, bm25, hybrid = map(load_json, (vector_path, bm25_path, hybrid_path))
    question_sha = file_hash(questions_path)
    validate_inputs(manifest, chunks, questions, vector, bm25, hybrid, question_sha)
    inputs = {str(Path(p).resolve()): file_hash(p) for p in (
        Path(corpus_dir) / "manifest.json", Path(corpus_dir) / "chunks.jsonl",
        questions_path, vector_path, bm25_path, hybrid_path)}
    scorer = OnnxReranker(model_dir, max_length=max_length, batch_size=batch_size, threads=threads)
    result = evaluate(chunks, questions, vector, bm25, hybrid, scorer,
                      candidate_depth=candidate_depth, repeats=repeats, warmups=warmups, mode=mode)
    configuration = {"candidate_depth": candidate_depth, "repeats": repeats, "warmups_after_first_call": warmups,
                     "input_mode": mode, "input_version": INPUT_VERSION,
                     "rrf": hybrid["rrf"], "tie_break": "reranker_score descending, chunk_id ascending"}
    result.update({"corpus_fingerprint": manifest["corpus_fingerprint"], "questions_sha256": question_sha,
                   "question_count": len(questions), "configuration": configuration, "model": scorer.provenance,
                   "input_files_sha256": inputs, "errors": [],
                   "experiment_fingerprint": fingerprint([inputs, configuration, scorer.provenance]),
                   "runtime": {"python": sys.version, "platform": platform.platform(),
                               "created_at": datetime.now(timezone.utc).isoformat()},
                   "limitations": [
                       "Frozen stage_two_v1 is only 9 chunks / 10 dev questions; no holdout/generalization claim.",
                       "Same truncated RRF candidate pool on both sides; missing candidates cannot be recovered.",
                       "Saved vector/BM25 results are replayed; timing excludes embedding, initial retrieval, disk reads and networking. This is post-retrieval latency, not end-to-end retrieval latency.",
                       "Model hashing/loading and first inference are separate from repeated warm timings; tokenization, pair scoring and sorting are included in reranker timing.",
                       "Reranking scores are not calibrated probabilities and do not validate answer correctness or refusal behavior.",
                       "Q10 is ranked for diagnostics only; no answer generation or safe-refusal evaluation is performed.",
                       "Content mode cannot directly use speaker/time metadata; metadata mode is a separate controlled input variant.",
                       "Longest-first token truncation may omit evidence beyond max_length; original full source text is preserved in results.",
                   ]})
    result["timing"]["model_load_ms"] = scorer.load_ms
    result["original_full_rrf_summary"] = hybrid["summary"]
    if any(file_hash(p) != sha for p, sha in inputs.items()):
        raise RuntimeError("experiment inputs changed; results not published")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".reranker-", dir=output.parent) as temp:
        staging = Path(temp) / "result"
        staging.mkdir()
        (staging / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        (staging / "report.md").write_text(render_report(result), encoding="utf-8")
        staging.rename(output)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--model-dir", required=True)
    parser.add_argument("--corpus", default="eval_data/stage_two_v1")
    parser.add_argument("--questions", default="annotations/stage_two_v1/questions.ai_proposed.jsonl")
    parser.add_argument("--vector-results", default="eval_runs/stage_two_v1/vector_01/results.json")
    parser.add_argument("--bm25-results", default="eval_runs/stage_two_v1/bm25_01/results.json")
    parser.add_argument("--rrf-results", default="eval_runs/stage_two_v1/hybrid_rank_fixed_01/results.json")
    parser.add_argument("--candidate-depth", type=int, default=5)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--input-mode", choices=("content", "metadata"), default="content")
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--max-length", type=int, default=512)
    parser.add_argument("--threads", type=int, default=2)
    args = parser.parse_args()
    try:
        result = run(args.output, args.corpus, args.questions, args.vector_results, args.bm25_results,
                     args.rrf_results, args.model_dir, candidate_depth=args.candidate_depth,
                     repeats=args.repeats, warmups=args.warmups, mode=args.input_mode,
                     batch_size=args.batch_size, max_length=args.max_length, threads=args.threads)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Reranker experiment failed: {exc}\n")
    print(json.dumps({"output": args.output, "question_count": result["question_count"],
                      "experiment_fingerprint": result["experiment_fingerprint"]}))


if __name__ == "__main__":
    main()
