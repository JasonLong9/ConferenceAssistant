"""Verify SQLite migration, citation provenance and MySQL meeting-list indexes."""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from meeting_rag.chunks import build_chunks
from meeting_rag.mysql_tasks import MySQLTaskConnection
from meeting_rag.real_agent import open_milvus_service
from meeting_rag.service import RagService
from meeting_rag.sql_queries import meeting_page_query
from meeting_rag.vectors import ChromaIndex, HashEmbedding
from migrate_meeting_metadata import migrate
from verify_mysql_tasks import measure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--milvus-uri", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    dsn = os.environ["CONFERENCE_MYSQL_TEST_DSN"]
    with MySQLTaskConnection(dsn) as db:
        if db.execute("SHOW TABLES").fetchone():
            parser.error("test database must be empty")
    embedding = HashEmbedding()
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        db_path = root / "source.sqlite3"
        original = RagService(db_path, ChromaIndex(root / "source-chroma", embedding))
        try:
            for index in range(3):
                original.ingest_chunks(build_chunks(f"meeting-{index}", f"Meeting {index}", [
                    {"text": "Friday release", "speaker_id": "Speaker 1", "start_time": 4.0, "end_time": 9.0},
                ]))
        finally:
            original.close()
        destination = open_milvus_service(root / "target", embedding, args.milvus_uri,
                                          "migration_" + uuid4().hex, mysql_dsn=dsn)
        try:
            assert migrate(db_path, destination) == {"meetings": 3, "chunks": 3}
            assert migrate(db_path, destination) == {"meetings": 3, "chunks": 3}
            assert not (root / "target/chunks.sqlite3").exists()
            hit = destination.search("Friday release", "meeting-0", mode="hybrid")[0]
            assert (hit["speaker_id"], hit["start_time"], hit["end_time"]) == ("Speaker 1", 4.0, 9.0)
            first = destination.list_meetings(limit=2)
            second = destination.list_meetings(limit=2, cursor=first["next_cursor"])
            assert len({row["meeting_id"] for row in first["meetings"] + second["meetings"]}) == 3
            destination.delete_meeting("meeting-1")
            assert len(destination.list_meetings()["meetings"]) == 2

            with MySQLTaskConnection(dsn) as db:
                start = datetime(2025, 1, 1)
                with db.connection.cursor() as cursor:
                    cursor.executemany(
                        "INSERT INTO meetings(meeting_id,meeting_name,ready_version,status,updated_at) "
                        "VALUES (%s,%s,%s,%s,%s)",
                        [(f"fixture-{i}", "Synthetic meeting", "a" * 64 if i % 3 else None,
                          "ready" if i % 3 else "indexing", start + timedelta(seconds=i))
                         for i in range(12000)],
                    )
                first = destination.list_meetings(limit=30)
                queries = {}
                for name, token in (("first_page", None), ("cursor_page", first["next_cursor"])):
                    sql, params, _ = meeting_page_query(30, token, mysql=True)
                    baseline_sql = sql.replace("FROM meetings", "FROM meetings IGNORE INDEX (meetings_visible_page)")
                    before, baseline = measure(db, baseline_sql, params)
                    after, indexed = measure(db, sql, params)
                    assert before == after and after
                    assert indexed["explain"]["key"] == "meetings_visible_page", indexed
                    queries[name] = {"without_index": baseline, "with_index": indexed}
                report = {"server": db.execute("SELECT VERSION()").fetchone()[0],
                          "migration_and_provenance": "passed", "seed_meetings": 12000, "queries": queries}
        finally:
            try:
                destination.index.client.drop_collection(destination.index.name)
            finally:
                destination.close()
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)


if __name__ == "__main__":
    main()
