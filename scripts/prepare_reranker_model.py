"""Explicit public model download; the experiment itself always stays offline."""
import argparse
import json
import re
from pathlib import Path


REPO = "BAAI/bge-reranker-base"
REVISION = "2cfc18c9415c912f9d8155881c133215df768a70"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=".rag-reranker-model/bge-reranker-base")
    parser.add_argument("--revision", default=REVISION, help="immutable 40-character model commit")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.revision):
        parser.error("--revision must be an immutable 40-character commit")
    from huggingface_hub import hf_hub_download
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    receipt = {"repository": REPO, "revision": args.revision,
               "files": ["config.json", "tokenizer.json", "onnx/model.onnx"]}
    receipt_path = output / "download_receipt.json"
    if receipt_path.exists() and json.loads(receipt_path.read_text(encoding="utf-8")) != receipt:
        parser.error("existing model receipt differs; choose a separate output directory")
    for name in receipt["files"]:
        hf_hub_download(REPO, name, revision=args.revision, local_dir=str(output))
    receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), **receipt}))


if __name__ == "__main__":
    main()
