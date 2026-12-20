"""Compare raw and simplified-normalized CER, named-term hits, and recorded cost."""
import argparse
import json
from pathlib import Path

from opencc import OpenCC
from evaluate_p0_live import cer
from evaluate_p1_rag import usage_cost


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument("--input-price", type=float, default=.30)
    parser.add_argument("--output-price", type=float, default=1.20)
    parser.add_argument("--cache-price", type=float, default=.015)
    args = parser.parse_args()
    fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
    cc = OpenCC("t2s")
    for report in args.reports:
        row = json.loads(report.read_text(encoding="utf-8"))["holdout"]
        text = row["result"]["transcript"]
        normalized = "".join(c for c in cc.convert(text) if c.isalnum())
        terms = fixture.get("terms", [])
        hits = {term: cc.convert(term) in normalized for term in terms}
        distractors = [term for term in fixture.get("distractor_terms", []) if cc.convert(term) in normalized]
        print(json.dumps({"report": str(report),
                          "raw_cer": cer(args.reference, fixture["start_seconds"], fixture["end_seconds"], text),
                          "simplified_cer": cer(args.reference, fixture["start_seconds"], fixture["end_seconds"],
                                                text, simplify=True),
                          "term_hits": hits, "distractor_hits": distractors, "total_seconds": row["total"],
                          "processing_timings": row["result"].get("processing_timings_seconds"),
                          "usage": row.get("usage"),
                          "estimated_cost_cny": usage_cost(row["usage"], args.input_price, args.output_price,
                                                           args.cache_price) if row.get("usage") else None},
                         ensure_ascii=False))


if __name__ == "__main__":
    main()
