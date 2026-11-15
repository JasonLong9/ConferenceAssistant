from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from meeting_rag.metadata_bm25 import (MetadataBM25Index, WEIGHTS, SOURCE_ALIASES,
    CONFIG_VERSION, NORMALIZATION_RULE, RANKING_RULE)
from evaluation.schema import load_corpus, validate_questions, read_questions


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_jsonl(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def metric(rows, relevant, k):
    ids = [r["chunk_id"] for r in rows[:k]]
    hits = [i for i, x in enumerate(ids, 1) if x in relevant]
    if not relevant:
        return {"hit": None, "recall": None, "mrr": None}
    return {"hit": int(bool(hits)), "recall": len(set(ids) & set(relevant)) / len(relevant), "mrr": 1 / hits[0] if hits else 0.0}


def validate_experiment_inputs(config, manifest, chunks, questions):
    validation = validate_questions(questions, manifest, chunks, require_reviewed=True)
    if not validation["valid"] or not validation["formal_ready"]:
        raise ValueError("question validation failed: " + "; ".join(validation["errors"]))
    expected_aliases = {k: list(v) for k, v in SOURCE_ALIASES.items()}
    if config.get("weights") != WEIGHTS or config.get("source_aliases") != expected_aliases:
        raise ValueError("frozen metadata weights or aliases do not match implementation")
    if config.get("normalization") != NORMALIZATION_RULE or config.get("ranking") != RANKING_RULE:
        raise ValueError("frozen normalization or ranking rule mismatch")
    documents = {c["chunk_id"]: c for c in chunks}
    for q in questions:
        meeting = q.get("meeting_id")
        scope = {cid for cid, c in documents.items() if meeting is None or c.get("meeting_id") == meeting}
        if not set(q.get("relevant_chunk_ids", [])).issubset(scope):
            raise ValueError(f"{q.get('id')}: relevant chunk crosses meeting scope")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="evaluation/configs/stage_two_v1_metadata_bm25.json")
    ap.add_argument("--run-dir", required=True)
    args = ap.parse_args()
    config_path = Path(args.config)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    corpus_dir = Path(config["corpus_dir"])
    chunks_path = corpus_dir / "chunks.jsonl"
    questions_path = Path(config["questions"])
    manifest = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
    verified_manifest, chunks = load_corpus(corpus_dir)
    questions = read_questions(questions_path)
    try:
        validate_experiment_inputs(config, verified_manifest, chunks, questions)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    ids = {c["chunk_id"] for c in chunks}
    errors = []
    for q in questions:
        if q.get("corpus_fingerprint") != manifest.get("corpus_fingerprint"):
            errors.append(f"{q.get('id')}: corpus fingerprint mismatch")
        missing = set(q.get("relevant_chunk_ids", [])) - ids
        if missing:
            errors.append(f"{q.get('id')}: missing chunk IDs {sorted(missing)}")
    if errors:
        raise SystemExit("; ".join(errors))
    index = MetadataBM25Index(chunks, weights=config["weights"])
    index.bind_corpus_fingerprint(manifest["corpus_fingerprint"])
    ks = config["global_k_values"]
    out_questions = []
    for q in questions:
        rows = index.search(q["question"], meeting_id=q.get("meeting_id"), top_k=config["candidate_depth"])
        relevant = q.get("relevant_chunk_ids", [])
        question_ks = config["global_k_values"] if q.get("meeting_id") is None else config["k_values"]
        metrics = {str(k): metric(rows, relevant, k) for k in question_ks}
        out_questions.append({"question_id": q["id"], "question": q["question"], "meeting_id": q.get("meeting_id"), "expected_behavior": q.get("expected_behavior"), "relevant_chunk_ids": relevant, "results": rows, "metrics": metrics, "positive_metrics_excluded": not bool(relevant)})
    summary = {"all": {}, "by_category": {}}
    categories = {q["id"]: q.get("category", "unknown") for q in questions}
    for k in ks:
        vals = [x["metrics"][str(k)] for x in out_questions if not x["positive_metrics_excluded"] and str(k) in x["metrics"]]
        summary["all"][str(k)] = {name: sum(v[name] for v in vals) / len(vals) if vals else None for name in ("hit", "recall", "mrr")} | {"count": len(vals)}
    for cat in sorted(set(categories.values())):
        summary["by_category"][cat] = {}
        for k in ks:
            members = [x for x in out_questions if categories[x["question_id"]] == cat and not x["positive_metrics_excluded"] and str(k) in x["metrics"]]
            summary["by_category"][cat][str(k)] = {name: sum(x["metrics"][str(k)][name] for x in members) / len(members) if members else None for name in ("hit", "recall", "mrr")} | {"count": len(members)}
    output = Path(args.run_dir)
    output.mkdir(parents=True, exist_ok=True)
    metadata = {"corpus_fingerprint": manifest["corpus_fingerprint"], "question_sha256": sha256(questions_path), "config_sha256": sha256(config_path), "config_fingerprint": index.config_fingerprint, "index_fingerprint": index.index_fingerprint, "experiment_fingerprint": __import__('hashlib').sha256((index.index_fingerprint + index.config_fingerprint + sha256(questions_path)).encode()).hexdigest(), "weights": config["weights"], "normalization": config["normalization"], "source_aliases": SOURCE_ALIASES, "ranking": config["ranking"], "index_version": index.index_version, "chunk_count": len(chunks)}
    (output / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "questions.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False, sort_keys=True) for x in out_questions) + "\n", encoding="utf-8")
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "results.json").write_text(json.dumps({**metadata, "questions": out_questions, "summary": summary}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
