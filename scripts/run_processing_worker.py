"""Run the durable single-worker material pipeline."""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from meeting_rag.processing import MaterialProcessor, TaskStore, run_worker


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=".conferenceassistant/processing.sqlite3")
    parser.add_argument("--storage", default=".conferenceassistant/storage")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument("--rag-data-dir", help="existing RagService data directory; omit to leave index pending")
    parser.add_argument("--milvus-uri")
    parser.add_argument("--milvus-namespace")
    parser.add_argument("--offline-index", action="store_true", help="explicit mutually-exclusive maintenance mode; never use with API")
    args = parser.parse_args()
    if args.rag_data_dir and not args.offline_index:
        parser.error("--rag-data-dir is an offline maintenance entry; pass --offline-index and stop the API first")
    from dotenv import load_dotenv
    load_dotenv(Path(".env"), override=False)
    mysql_dsn = os.getenv("CONFERENCE_MYSQL_DSN")
    store = TaskStore(args.db, args.storage, mysql_dsn=mysql_dsn)
    indexer = None
    rag_service = None
    if args.rag_data_dir:
        from meeting_rag.chunks import build_chunks
        from meeting_rag.real_agent import open_production_service
        rag_path = Path(args.rag_data_dir)
        if mysql_dsn or args.milvus_uri:
            if not args.milvus_uri or not args.milvus_namespace:
                parser.error("offline Milvus indexing requires --milvus-uri and --milvus-namespace")
            rag_service = open_production_service(
                args.rag_data_dir, milvus_uri=args.milvus_uri, milvus_namespace=args.milvus_namespace,
                milvus_token=os.getenv("CONFERENCE_MILVUS_TOKEN"), mysql_dsn=mysql_dsn,
            )
        elif (rag_path / "chunks.sqlite3").is_file() and (rag_path / "chroma" / "chroma.sqlite3").is_file():
            rag_service = open_production_service(args.rag_data_dir)
        else:
            from meeting_rag.service import RagService
            from meeting_rag.vectors import ChromaIndex, OnnxBGEEmbedding
            embedder = OnnxBGEEmbedding(local_files_only=True)
            rag_service = RagService(rag_path / "chunks.sqlite3", ChromaIndex(rag_path / "chroma", embedder))

        def indexer(meeting_id, text, segments, summary=""):
            normalized = []
            for item in segments:
                if not all(k in item for k in ("start", "end", "text")):
                    continue
                normalized.append({"start_time": float(item["start"]), "end_time": float(item["end"]),
                                   "speaker_id": item.get("speaker_id") or "Unknown", "text": item["text"]})
            chunks = build_chunks(meeting_id, meeting_id, normalized, minutes=summary or text,
                                  max_chars=500, max_pause_seconds=3.0)
            rag_service.ingest_chunks(chunks)

    client = None
    if os.getenv("CONFERENCE_AI_MINUTES") == "1" and os.getenv("CONFERENCE_MODEL_MODE") != "mock":
        from meeting_rag.real_agent import ChatClient
        try:
            client = ChatClient()
            print("Minutes model:", client.model)
        except (ValueError, RuntimeError):
            print("No configured minutes provider; using local excerpts.")
    processor = MaterialProcessor(store, indexer=indexer, minutes_client=client)
    if not args.once and os.getenv("CONFERENCE_ASR_PRELOAD") == "1":
        try:
            processor.prepare_audio()
            print("Transcription ready:", processor.transcriber.device)
        except Exception as exc:
            print("Audio preload failed, will retry on demand:", type(exc).__name__)
    try:
        run_worker(store, processor, once=args.once, poll_seconds=args.poll_seconds)
    finally:
        if rag_service:
            rag_service.close()


if __name__ == "__main__":
    main()
