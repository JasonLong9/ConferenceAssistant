"""Read-only environment/index inventory; never prints credential values."""
import hashlib
import importlib.metadata
import json
import os
import shutil
import sqlite3
import sys
import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output")
    args = parser.parse_args()
    from dotenv import load_dotenv
    load_dotenv(Path(".env"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from meeting_rag.runtime_config import PROVIDERS
    mode = os.getenv("CONFERENCE_MODEL_MODE", "public").strip().lower()
    key_name = (PROVIDERS[mode][2] if mode in PROVIDERS else
                "CONFERENCE_MODEL_API_KEY" if mode == "private" else "DEEPSEEK_API_KEY")
    result = {"python": sys.executable, "git": shutil.which("git"),
              "credential_present": bool(os.getenv(key_name)), "packages": {}, "indexes": {}}
    for package in ("langgraph", "chromadb", "onnxruntime", "huggingface-hub", "tokenizers"):
        try:
            result["packages"][package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            result["packages"][package] = None
    for directory in (".rag-real", ".rag-data"):
        path = Path(directory) / "chunks.sqlite3"
        if path.is_file():
            db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                result["indexes"][directory] = {
                    "meetings": db.execute("SELECT meeting_id, meeting_name, status FROM meetings").fetchall(),
                    "chunks": db.execute("SELECT chunk_id, meeting_id, source_type, speaker_id, start_time, end_time FROM chunks").fetchall(),
                    "settings": db.execute("SELECT * FROM settings").fetchall()}
            finally:
                db.close()
    encoded = json.dumps(result, ensure_ascii=True, indent=2)
    if args.output:
        path = Path(args.output)
        if path.exists():
            raise FileExistsError("refusing to overwrite preflight record")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(encoded, encoding="utf-8")
    print(encoded)


if __name__ == "__main__":
    main()
