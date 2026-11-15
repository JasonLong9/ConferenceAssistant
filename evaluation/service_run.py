"""Compare the actual application retrieval paths on a frozen corpus."""

import argparse
import json
import os
import time
from dataclasses import fields
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from meeting_rag.chunks import MeetingChunk
from meeting_rag.real_agent import open_milvus_service
from meeting_rag.reranker import OnnxReranker
from meeting_rag.service import RETRIEVAL_MODES, RagService
from meeting_rag.vectors import ChromaIndex, HashEmbedding, OnnxBGEEmbedding

from .metrics import aggregate
from .schema import load_corpus, read_questions, validate_questions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--questions", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--reranker-model", required=True)
    parser.add_argument("--milvus-uri")
    parser.add_argument("--embedding", choices=("bge-onnx", "hash"), default="bge-onnx")
    parser.add_argument("--require-reviewed", action="store_true")
    args = parser.parse_args()
    mysql_dsn = os.getenv("CONFERENCE_MYSQL_TEST_DSN")
    if mysql_dsn and not args.milvus_uri:
        parser.error("MySQL evaluation requires --milvus-uri")
    if mysql_dsn:
        from meeting_rag.mysql_tasks import MySQLTaskConnection
        with MySQLTaskConnection(mysql_dsn) as db:
            if db.execute("SHOW TABLES").fetchone():
                parser.error("use an empty MySQL test database")
    manifest, chunks = load_corpus(args.corpus)
    questions = read_questions(args.questions)
    validation = validate_questions(questions, manifest, chunks, args.require_reviewed)
    if not validation["valid"] or not questions:
        parser.error(str(validation["errors"] or "empty evaluation set"))
    embedder = (OnnxBGEEmbedding(local_files_only=True) if args.embedding == "bge-onnx"
                else HashEmbedding())
    scorer = OnnxReranker(args.reranker_model)
    report = {"corpus_fingerprint": manifest["corpus_fingerprint"], "embedding": embedder.identity,
              "reranker": scorer.provenance, "labels": validation,
              "vector_backend": "milvus" if args.milvus_uri else "chroma",
              "metadata_backend": "mysql" if mysql_dsn else "sqlite", "methods": {}}
    # Chroma's native persistent client can retain Windows file handles until process exit.
    with TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        path = Path(temp)
        if args.milvus_uri:
            uri = str(path / "milvus.db") if args.milvus_uri == "lite" else args.milvus_uri
            service = open_milvus_service(path, embedder, uri, "eval_" + uuid4().hex,
                                          token=os.getenv("CONFERENCE_MILVUS_TOKEN"), reranker=scorer,
                                          mysql_dsn=mysql_dsn)
        else:
            service = RagService(path / "chunks.sqlite3", ChromaIndex(path / "chroma", embedder),
                                 reranker=scorer)
        try:
            for _, group in groupby(sorted(chunks, key=lambda row: row["meeting_id"]),
                                    key=lambda row: row["meeting_id"]):
                service.ingest_chunks(MeetingChunk(**{f.name: row.get(f.name) for f in fields(MeetingChunk)})
                                      for row in group)
            for mode in RETRIEVAL_MODES:
                rows = []
                for question in questions:
                    started = time.perf_counter()
                    hits = service.search(question["question"], question["meeting_id"], 5, mode=mode)
                    rows.append({
                        "id": question["id"], "category": question["category"],
                        "expected_behavior": question["expected_behavior"],
                        "relevant_chunk_ids": question["relevant_chunk_ids"],
                        "ranked_ids": [row["chunk_id"] for row in hits],
                        "elapsed_ms": (time.perf_counter() - started) * 1000,
                    })
                report["methods"][mode] = {"rows": rows,
                                           "metrics": {k: aggregate(rows, k=k) for k in (1, 2, 3, 5)}}
        finally:
            try:
                if args.milvus_uri:
                    service.index.client.drop_collection(service.index.name)
            finally:
                service.close()
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
