"""Stage A only: frozen chunks and provenance, no indexing or evaluation."""
import argparse
import json
import sys
from pathlib import Path

from meeting_rag.corpus import CorpusError, export_corpus, verify_copy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--out", default="eval_data/stage_two_v1")
    parser.add_argument("--model-cache", default=str(Path.home()/".cache/huggingface/hub"))
    parser.add_argument("--verify-copy", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.verify_copy:
        print(json.dumps(verify_copy(json.loads(Path(args.verify_copy).read_text(encoding="utf-8")))))
        return
    try:
        result = export_corpus(args.source, args.out, Path(__file__).resolve().parents[1], args.model_cache)
    except (CorpusError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(dict(corpus_fingerprint=result["corpus_fingerprint"], chunks=result["chunk_count"], output=args.out)))


if __name__ == "__main__":
    main()
