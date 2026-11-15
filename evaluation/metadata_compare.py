from __future__ import annotations

import argparse
import json
from pathlib import Path


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", required=True)
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--output", default=None)
    args = ap.parse_args()
    a = read(Path(args.baseline) / "results.json")
    b = read(Path(args.candidate) / "results.json")
    a_question_sha = a.get("questions_sha256", a.get("question_sha256"))
    b_question_sha = b.get("questions_sha256", b.get("question_sha256"))
    if a["corpus_fingerprint"] != b["corpus_fingerprint"] or a_question_sha != b_question_sha:
        raise SystemExit("baseline/candidate corpus or question fingerprint mismatch")
    a_by = {q["id"]: q for q in a["questions"]}
    b_by = {q["question_id"]: q for q in b["questions"]}
    if set(a_by) != set(b_by):
        raise SystemExit("question ID sets differ")
    rows = []
    for qid in sorted(a_by):
        aq, bq = a_by[qid], b_by[qid]
        a_ids = aq.get("ranked_ids", [r["chunk_id"] for r in aq.get("ranked", [])])
        b_ids = [r["chunk_id"] for r in bq.get("results", [])]
        metric_diff = {}
        for k in (1, 2, 3):
            am = aq.get("metrics", {}).get(str(k), {"hit": None, "recall": None, "mrr": None})
            bm = bq.get("metrics", {}).get(str(k), {"hit": None, "recall": None, "mrr": None})
            am = am or {"hit": None, "recall": None, "mrr": None}
            bm = bm or {"hit": None, "recall": None, "mrr": None}
            metric_diff[str(k)] = {name: (None if am[name] is None or bm[name] is None else bm[name] - am[name]) for name in ("hit", "recall", "mrr")}
        rows.append({"question_id": qid, "baseline_ranked_ids": a_ids, "candidate_ranked_ids": b_ids, "ranking_changed": a_ids != b_ids, "baseline_metrics": aq.get("metrics", {}), "candidate_metrics": bq.get("metrics", {}), "metric_delta": metric_diff, "candidate_excluded_from_positive_metrics": bq.get("positive_metrics_excluded", False)})
    output = {"corpus_fingerprint": a["corpus_fingerprint"], "question_sha256": a_question_sha, "baseline": str(args.baseline), "candidate": str(args.candidate), "questions": rows}
    dest = Path(args.output) if args.output else Path(args.candidate) / "comparison.json"
    dest.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
