"""Read published SQLite snapshots and rebuild them in MySQL and Milvus."""

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from meeting_rag.chunks import MeetingChunk, digest
from meeting_rag.real_agent import open_production_service


def migrate(source, service):
    fields = tuple(MeetingChunk.__dataclass_fields__)
    meetings = chunks = 0
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        for row in db.execute("SELECT meeting_id, ready_version FROM meetings WHERE ready_version IS NOT NULL ORDER BY meeting_id"):
            meeting_id, snapshot = row
            batch = [MeetingChunk(**{field: item[field] for field in fields})
                     for item in db.execute("SELECT * FROM chunks WHERE meeting_id=? AND snapshot=?",
                                            (meeting_id, snapshot))]
            if not batch or digest([meeting_id, batch[0].source_version]) != snapshot:
                raise ValueError("SQLite ready snapshot is incomplete or inconsistent")
            existing = service.db.execute(
                "SELECT ready_version, pending_version FROM meetings WHERE meeting_id=?", (meeting_id,),
            ).fetchone()
            if existing and (existing["ready_version"] not in (None, snapshot)
                             or existing["pending_version"] not in (None, snapshot)):
                raise ValueError("destination already has a different version of a source meeting")
            chunks += service.ingest_chunks(batch)
            meetings += 1
    return {"meetings": meetings, "chunks": chunks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", required=True, type=Path)
    parser.add_argument("--milvus-uri", required=True)
    parser.add_argument("--milvus-namespace", required=True)
    parser.add_argument("--data-dir", default=".rag-milvus")
    args = parser.parse_args()
    from dotenv import load_dotenv
    load_dotenv(override=False)
    dsn = os.getenv("CONFERENCE_MYSQL_DSN")
    if not dsn:
        parser.error("set CONFERENCE_MYSQL_DSN")
    if not args.sqlite.is_file():
        parser.error("SQLite source file does not exist")
    with closing(open_production_service(
        args.data_dir, milvus_uri=args.milvus_uri, milvus_namespace=args.milvus_namespace,
        milvus_token=os.getenv("CONFERENCE_MILVUS_TOKEN"), mysql_dsn=dsn,
    )) as service:
        print(json.dumps(migrate(args.sqlite, service)))


if __name__ == "__main__":
    main()
