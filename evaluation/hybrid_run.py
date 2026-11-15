"""Run rank-only RRF from the frozen vector and BM25 baseline results."""

import argparse
import hashlib
import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from evaluation.metrics import aggregate, ranking_metrics
from evaluation.schema import load_corpus, read_questions, validate_questions
from meeting_rag.hybrid import rrf_fuse


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_result(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def run(output_dir, corpus_dir, questions_path, vector_results, bm25_results):
    started = time.time()
    output_dir = Path(output_dir)
    manifest, chunks = load_corpus(corpus_dir)
    questions = read_questions(questions_path)
    validation = validate_questions(questions, manifest, chunks, require_reviewed=True)
    if not validation["valid"]:
        raise ValueError("questions failed strict validation: " + "; ".join(validation["errors"]))
    vector = load_result(vector_results)
    bm25 = load_result(bm25_results)
    expected_qsha = sha256_file(questions_path)
    for name, result, expected_index in (("vector", vector, "9db7ba4b496a364cd593d365fbea356d25b67282d7be3badad22a8703ea95852"),
                                         ("bm25", bm25, "521bcde8ba205cc7d39d25f116e62a72d666445b8d2ba4fb59af0e0ebf4cdf00")):
        if result["corpus_fingerprint"] != manifest["corpus_fingerprint"]:
            raise ValueError(f"{name} corpus fingerprint mismatch")
        if result["questions_sha256"] != expected_qsha:
            raise ValueError(f"{name} questions hash mismatch")
        if result["index_fingerprint"] != expected_index:
            raise ValueError(f"{name} index fingerprint mismatch")
        if [q["id"] for q in result["questions"]] != [q["id"] for q in questions]:
            raise ValueError(f"{name} question IDs differ")
    chunks_by_id = {chunk["chunk_id"]: chunk for chunk in chunks}
    per_question = []
    for question, vector_row, bm25_row in zip(questions, vector["questions"], bm25["questions"]):
        vector_ranked = vector_row["ranked"]
        bm25_ranked = bm25_row["ranked"]
        if vector_row["meeting_id"] != question["meeting_id"] or bm25_row["meeting_id"] != question["meeting_id"]:
            raise ValueError(f"meeting filter mismatch for {question['id']}")
        fused = rrf_fuse(vector_ranked, bm25_ranked, chunks, rrf_k=60, meeting_id=question["meeting_id"])
        max_k = 5 if question["meeting_id"] is None else 3
        row = {
            "id": question["id"], "category": question["category"],
            "expected_behavior": question["expected_behavior"], "meeting_id": question["meeting_id"],
            "relevant_chunk_ids": question["relevant_chunk_ids"],
            "vector_ranked_ids": [item["chunk_id"] for item in vector_ranked],
            "bm25_ranked_ids": [item["chunk_id"] for item in bm25_ranked],
            "ranked": fused, "ranked_ids": [item["chunk_id"] for item in fused], "metrics": {},
        }
        for k in (1, 2, 3, 5):
            if k <= max_k:
                row["metrics"][str(k)] = (ranking_metrics(row["ranked_ids"], question["relevant_chunk_ids"], k)
                                           if question["expected_behavior"] == "answer" else None)
        per_question.append(row)
    summaries = {str(k): aggregate(per_question, k=k) for k in (1, 2, 3)}
    summaries["5"] = aggregate([row for row in per_question if row["meeting_id"] is None], k=5)
    output_dir.mkdir(parents=True, exist_ok=True)
    result = {
        "corpus_fingerprint": manifest["corpus_fingerprint"],
        "vector_index_fingerprint": vector["index_fingerprint"],
        "bm25_index_fingerprint": bm25["index_fingerprint"], "questions_sha256": expected_qsha,
        "question_count": len(questions), "rrf": {"rrf_k": 60, "candidate_depth": 5,
        "ranking": ["rrf_score_descending", "chunk_id_ascending"], "source": "rank_only"},
        "retrieval": {"filters": "meeting_id exact match; null means global", "final_k": [1, 2, 3, 5]},
        "questions": per_question, "summary": summaries, "errors": [],
        "runtime": {"python": sys.version, "platform": platform.platform(),
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "elapsed_seconds": time.time() - started, "command": " ".join(sys.argv),
                    "vector_results": str(vector_results), "bm25_results": str(bm25_results)},
    }
    (output_dir / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--corpus", default="eval_data/stage_two_v1")
    parser.add_argument("--questions", default="annotations/stage_two_v1/questions.ai_proposed.jsonl")
    parser.add_argument("--vector-results", default="eval_runs/stage_two_v1/vector_01/results.json")
    parser.add_argument("--bm25-results", default="eval_runs/stage_two_v1/bm25_01/results.json")
    args = parser.parse_args()
    result = run(args.output, args.corpus, args.questions, args.vector_results, args.bm25_results)
    print(json.dumps({"output": args.output, "question_count": result["question_count"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
