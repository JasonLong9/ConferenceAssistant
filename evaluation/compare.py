"""Compare vector, BM25 and RRF results by question and metric."""

import argparse
import json
from pathlib import Path


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def compare(vector_path, bm25_path, hybrid_path, output_path):
    vector, bm25, hybrid = _load(vector_path), _load(bm25_path), _load(hybrid_path)
    if not (vector["corpus_fingerprint"] == bm25["corpus_fingerprint"] == hybrid["corpus_fingerprint"]):
        raise ValueError("corpus fingerprints differ")
    rows = []
    for v, b, h in zip(vector["questions"], bm25["questions"], hybrid["questions"]):
        if not (v["id"] == b["id"] == h["id"]):
            raise ValueError("question IDs are not aligned")
        metric_deltas = {}
        for k in sorted(set(v["metrics"]) | set(b["metrics"]) | set(h["metrics"]), key=int):
            metric_deltas[k] = {}
            for metric in ("hit", "recall", "mrr"):
                hv = h["metrics"].get(k, {}).get(metric) if h["metrics"].get(k) else None
                vv = v["metrics"].get(k, {}).get(metric) if v["metrics"].get(k) else None
                bv = b["metrics"].get(k, {}).get(metric) if b["metrics"].get(k) else None
                metric_deltas[k][metric] = {"rrf_minus_vector": (hv - vv) if hv is not None and vv is not None else None,
                                             "rrf_minus_bm25": (hv - bv) if hv is not None and bv is not None else None}
        rows.append({"id": v["id"], "category": v["category"], "expected_behavior": v["expected_behavior"],
                     "vector_ranked_ids": v["ranked_ids"], "bm25_ranked_ids": b["ranked_ids"],
                     "rrf_ranked_ids": h["ranked_ids"], "vector_metrics": v["metrics"],
                     "bm25_metrics": b["metrics"], "rrf_metrics": h["metrics"], "metric_deltas": metric_deltas})
    deltas = {}
    for method_k in sorted(hybrid["summary"], key=int):
        deltas[method_k] = {}
        for metric in ("hit_at_k", "recall_at_k", "mrr_at_k"):
            hv = hybrid["summary"][method_k][metric]
            vv = vector["summary"].get(method_k, {}).get(metric)
            bv = bm25["summary"].get(method_k, {}).get(metric)
            deltas[method_k][metric] = {"rrf_minus_vector": hv - vv if hv is not None and vv is not None else None,
                                        "rrf_minus_bm25": hv - bv if hv is not None and bv is not None else None}
    result = {"corpus_fingerprint": hybrid["corpus_fingerprint"],
              "question_count": len(rows), "methods": {"vector": vector["index_fingerprint"],
              "bm25": bm25["index_fingerprint"], "rrf": hybrid.get("rrf")}, "questions": rows,
              "summary": {"vector": vector["summary"], "bm25": bm25["summary"], "rrf": hybrid["summary"], "deltas": deltas}}
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--vector", default="eval_runs/stage_two_v1/vector_01/results.json")
    parser.add_argument("--bm25", default="eval_runs/stage_two_v1/bm25_01/results.json")
    parser.add_argument("--hybrid", default="eval_runs/stage_two_v1/hybrid_01/results.json")
    parser.add_argument("--output", default="eval_runs/stage_two_v1/comparison/comparison.json")
    args = parser.parse_args()
    result = compare(args.vector, args.bm25, args.hybrid, args.output)
    print(json.dumps({"output": args.output, "question_count": result["question_count"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
