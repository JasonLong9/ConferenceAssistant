"""Run the reproducible Stage Two BM25 baseline."""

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
from meeting_rag.bm25 import BM25Index


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(output_dir, corpus_dir, questions_path):
    started = time.time()
    output_dir = Path(output_dir)
    manifest, chunks = load_corpus(corpus_dir)
    questions = read_questions(questions_path)
    validation = validate_questions(questions, manifest, chunks, require_reviewed=True)
    if not validation["valid"]:
        raise ValueError("questions failed strict validation: " + "; ".join(validation["errors"]))
    index = BM25Index(chunks)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "index.json").write_text(json.dumps({
        "corpus_fingerprint": manifest["corpus_fingerprint"],
        "index_fingerprint": index.index_fingerprint, "config": index.config,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    per_question = []
    for question in questions:
        max_k = 5 if question["meeting_id"] is None else 3
        ranked = index.search(question["question"], meeting_id=question["meeting_id"], top_k=max_k)
        row = {
            "id": question["id"], "category": question["category"],
            "expected_behavior": question["expected_behavior"], "meeting_id": question["meeting_id"],
            "relevant_chunk_ids": question["relevant_chunk_ids"], "ranked": ranked,
            "ranked_ids": [item["chunk_id"] for item in ranked], "metrics": {},
        }
        for k in (1, 2, 3, 5):
            if k <= max_k:
                row["metrics"][str(k)] = (ranking_metrics(row["ranked_ids"], question["relevant_chunk_ids"], k)
                                           if question["expected_behavior"] == "answer" else None)
        per_question.append(row)
    summaries = {str(k): aggregate(per_question, k=k) for k in (1, 2, 3)}
    summaries["5"] = aggregate([row for row in per_question if row["meeting_id"] is None], k=5)
    result = {
        "corpus_fingerprint": manifest["corpus_fingerprint"], "index_fingerprint": index.index_fingerprint,
        "questions_sha256": sha256_file(questions_path), "question_count": len(questions),
        "bm25": index.config,
        "retrieval": {"top_k": [1, 2, 3, 5], "filters": "meeting_id exact match; null means global",
                       "ranking": ["bm25_score_descending", "chunk_id_ascending"]},
        "questions": per_question, "summary": summaries, "errors": [],
        "runtime": {"python": sys.version, "platform": platform.platform(),
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "elapsed_seconds": time.time() - started, "command": " ".join(sys.argv)},
    }
    (output_dir / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--corpus", default="eval_data/stage_two_v1")
    parser.add_argument("--questions", default="annotations/stage_two_v1/questions.ai_proposed.jsonl")
    args = parser.parse_args()
    result = run(args.output, args.corpus, args.questions)
    print(json.dumps({"output": args.output, "index_fingerprint": result["index_fingerprint"],
                      "question_count": result["question_count"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
