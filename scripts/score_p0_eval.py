"""Score answer keyword coverage, refusal and exact transcript source matching.

This is a reproducible screening metric. Decide semantic correctness and
decision/action recall separately using the frozen human-readable checklist.
"""
import argparse
import json
import re
import unicodedata
from pathlib import Path


def normalize(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def includes(text, keyword):
    aliases = {"四十": "40", "四十五": "45", "二十": "20", "七票": "7票", "两票": "2票"}
    return any(normalize(word) in text for word in (keyword, aliases.get(keyword, keyword)))


def score(row, fixture):
    transcript = normalize(row["result"]["transcript"])
    questions = {item["question"]: item for item in fixture["questions"]}
    results = []
    for answer in row["qa"]:
        expected = questions[answer["question"]]
        text = normalize(re.sub(r"\[[^\]]+\]", "", answer["answer"]))
        missing = [keyword for keyword in expected["expected"] if not includes(text, keyword)]
        refused = answer["status"] == "abstained"
        passed = refused if expected.get("refuse") else answer["status"] == "answered" and not missing
        sources = answer.get("sources", [])
        matches = sum(bool(normalize(source["content"])) and normalize(source["content"]) in transcript
                      for source in sources)
        results.append({"question": answer["question"], "keyword_or_refusal_passed": passed,
                        "missing_keywords": missing, "sources_matched": matches,
                        "sources_total": len(sources), "seconds": answer["seconds"]})
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    synthetic = json.loads((root / "eval_data/p0_independent_meetings.json").read_text(encoding="utf-8"))
    holdout = json.loads((root / "eval_data/p0_aishell_holdout.json").read_text(encoding="utf-8"))
    fixtures = {row["id"]: row for row in synthetic["meetings"]}
    for path in args.reports:
        report = json.loads(path.read_text(encoding="utf-8"))
        results = score(report["holdout"], holdout) if "holdout" in report else [
            q for row in report["meetings"] for q in score(row, fixtures[row["id"]])]
        print(json.dumps({"report": str(path), "passed": sum(q["keyword_or_refusal_passed"] for q in results),
                          "questions": len(results), "sources_matched": sum(q["sources_matched"] for q in results),
                          "sources_total": sum(q["sources_total"] for q in results), "details": results},
                         ensure_ascii=False))


if __name__ == "__main__":
    main()
