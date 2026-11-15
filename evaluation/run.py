"""Run the reproducible Stage Two pure-vector baseline."""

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
from evaluation.vector_index import FrozenVectorIndex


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
    chunk_ids = {c["chunk_id"] for c in chunks}
    for q in questions:
        if not set(q["relevant_chunk_ids"]).issubset(chunk_ids):
            raise ValueError(f"unknown relevant chunk in {q['id']}")
    index = FrozenVectorIndex(chunks, index_dir=output_dir / "index").build()
    output_dir.mkdir(parents=True, exist_ok=True)
    top_ks = [1, 2, 3, 5]
    per_question = []
    for q in questions:
        max_k = 5 if q["meeting_id"] is None else 3
        ranked = index.search(q["question"], meeting_id=q["meeting_id"], top_k=max_k)
        row = {
            "id": q["id"], "category": q["category"], "expected_behavior": q["expected_behavior"],
            "meeting_id": q["meeting_id"], "relevant_chunk_ids": q["relevant_chunk_ids"],
            "ranked": ranked,
            "ranked_ids": [r["chunk_id"] for r in ranked],
            "metrics": {},
        }
        for k in top_ks:
            if k <= max_k:
                row["metrics"][str(k)] = (ranking_metrics(row["ranked_ids"], q["relevant_chunk_ids"], k)
                                           if q["expected_behavior"] == "answer" else None)
        per_question.append(row)
    summaries = {str(k): aggregate(per_question, k=k) for k in (1, 2, 3)}
    summaries["5"] = aggregate([row for row in per_question if row["meeting_id"] is None], k=5)
    result = {
        "corpus_fingerprint": manifest["corpus_fingerprint"],
        "index_fingerprint": index.index_fingerprint,
        "questions_sha256": sha256_file(questions_path),
        "question_count": len(questions),
        "embedding": index.config,
        "retrieval": {"top_k": top_ks, "filters": "meeting_id exact match; null means global",
                       "ranking": ["cosine_distance_ascending", "chunk_id_ascending"]},
        "questions": per_question,
        "summary": summaries,
        "errors": [],
        "runtime": {"python": sys.version, "platform": platform.platform(),
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "elapsed_seconds": time.time() - started,
                    "command": " ".join(sys.argv)},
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
