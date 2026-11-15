"""Validate human annotations against a frozen corpus; never infer relevance."""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from jsonschema import Draft202012Validator

from meeting_rag.corpus import fingerprint

EXPECTED_CORPUS = "ab5648cf56029bf65b8eb6f20d8525d6baecffa778cd9594005d14800b420424"
SCHEMA_PATH = Path(__file__).with_name("question.schema.json")


def load_corpus(directory):
    directory = Path(directory)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    raw = (directory / "chunks.jsonl").read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["chunks_jsonl_sha256"]:
        raise ValueError("chunks.jsonl hash mismatch")
    chunks = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    payload = dict(schema_version=manifest["schema_version"], corpus_version=manifest["corpus_version"], chunks=chunks,
        meeting_versions=[{k:m[k] for k in ("meeting_id", "source_version", "ready_version")} for m in manifest["meetings"]],
        embedding_identity=manifest["embedding"]["identity"], local_model_provenance=manifest["embedding"]["provenance"],
        adapter_configuration=manifest["embedding"]["current_adapter_configuration"],
        vector_configurations=manifest["embedding"]["actual_collection_configurations"])
    if fingerprint(payload) != manifest["corpus_fingerprint"] or manifest["corpus_fingerprint"] != EXPECTED_CORPUS:
        raise ValueError("unexpected or invalid corpus fingerprint")
    if len(chunks) != 9 or len({c["chunk_id"] for c in chunks}) != 9:
        raise ValueError("expected nine unique frozen chunks")
    return manifest, chunks


def validate_questions(questions, manifest, chunks, require_reviewed=False):
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    errors, ids = [], set()
    documents = {c["chunk_id"]: c for c in chunks}
    meetings = {c["meeting_id"] for c in chunks}
    for index, q in enumerate(questions, 1):
        prefix = f"record {index}"
        structural = list(validator.iter_errors(q))
        if structural:
            errors.extend(f"{prefix} {'.'.join(map(str,e.absolute_path))}: {e.message}" for e in structural)
            continue
        prefix += f" ({q['id']})"
        if q["id"] in ids:
            errors.append(f"{prefix}: duplicate question ID")
        ids.add(q["id"])
        if q["corpus_fingerprint"] != manifest["corpus_fingerprint"]:
            errors.append(f"{prefix}: corpus fingerprint mismatch")
        meeting = q["meeting_id"]
        if meeting is not None and meeting not in meetings:
            errors.append(f"{prefix}: unknown meeting_id {meeting}")
        scope = {c["chunk_id"] for c in chunks if meeting is None or c["meeting_id"] == meeting}
        for key in ("relevant_chunk_ids", "reviewed_chunk_ids"):
            for chunk_id in q[key]:
                if chunk_id not in documents:
                    errors.append(f"{prefix}: {key} contains unknown chunk_id {chunk_id}")
                elif chunk_id not in scope:
                    errors.append(f"{prefix}: {key} crosses meeting filter: {chunk_id}")
        reviewed = q["annotation_status"] == "reviewed"
        if require_reviewed and not reviewed:
            errors.append(f"{prefix}: formal labels require reviewed status")
        if reviewed:
            if q["split"] == "unassigned":
                errors.append(f"{prefix}: reviewed label requires dev or holdout split")
            if set(q["reviewed_chunk_ids"]) != scope:
                errors.append(f"{prefix}: human review must cover ALL chunks within scope, not just retrieved evidence")
            if not q["reviewer"].strip() or not q["review_notes"].strip():
                errors.append(f"{prefix}: reviewed label requires reviewer and review_notes")
            if q["uncertainty"] != "none":
                errors.append(f"{prefix}: uncertain labels cannot be marked reviewed")
            if not q["limitations_acknowledged"]:
                errors.append(f"{prefix}: reviewed label must acknowledge corpus limitations")
            if q["expected_behavior"] == "undetermined":
                errors.append(f"{prefix}: reviewed expected_behavior cannot be undetermined")
        if q["expected_behavior"] == "answer" and not q["relevant_chunk_ids"]:
            errors.append(f"{prefix}: answer requires at least one human-proposed relevant chunk")
        if q["expected_behavior"] in ("refuse", "undetermined") and q["relevant_chunk_ids"]:
            errors.append(f"{prefix}: refuse/undetermined requires empty relevant_chunk_ids")
        if q["expected_behavior"] == "refuse" and not q["evidence_missing_notes"].strip():
            errors.append(f"{prefix}: refusal requires explanation of missing evidence within frozen scope")
        if q["category"] == "cross_meeting" and meeting is not None:
            errors.append(f"{prefix}: cross_meeting requires global scope (meeting_id=null)")
        if q["category"] == "unanswerable" and q["expected_behavior"] == "answer":
            errors.append(f"{prefix}: unanswerable category conflicts with answer behavior")
        if q["expected_behavior"] == "refuse" and q["category"] != "unanswerable":
            errors.append(f"{prefix}: refusal label must use unanswerable category")
        if q["uncertainty"] != "none" and not q["uncertainty_notes"].strip():
            errors.append(f"{prefix}: uncertainty requires notes")
    if require_reviewed and not questions:
        errors.append("formal annotation set cannot be empty")
    return dict(valid=not errors, errors=errors, question_count=len(questions),
                status_counts=dict(Counter(q.get("annotation_status", "invalid") for q in questions if isinstance(q, dict))),
                formal_ready=bool(questions) and not errors and all(q.get("annotation_status") == "reviewed" for q in questions),
                note="Structural and scope validation only; semantic relevance and human review truthfulness require human verification.")


def read_questions(path):
    result = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                result.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSONL line {number}: {exc.msg}") from exc
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", default="eval_data/stage_two_v1")
    parser.add_argument("--questions", required=True)
    parser.add_argument("--require-reviewed", action="store_true")
    args = parser.parse_args()
    try:
        manifest, chunks = load_corpus(args.corpus)
        result = validate_questions(read_questions(args.questions), manifest, chunks, args.require_reviewed)
    except (ValueError, OSError) as exc:
        result = dict(valid=False, errors=[str(exc)])
    print(json.dumps(result, ensure_ascii=True, indent=2))
    if not result["valid"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
