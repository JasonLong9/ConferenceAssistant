"""Run the task lifecycle and measure the composite indexes in an empty MySQL database."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from meeting_rag.mysql_tasks import MySQLTaskConnection
from meeting_rag.processing import MaterialProcessor, TaskStore
from meeting_rag.sql_queries import task_page_query


def measure(db, sql, params):
    explain = db.execute("EXPLAIN " + sql, params).fetchone()
    samples = []
    for _ in range(20):
        start = time.perf_counter()
        rows = db.execute(sql, params).fetchall()
        samples.append((time.perf_counter() - start) * 1000)
    return rows, {"explain": explain, "median_ms": statistics.median(samples)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    dsn = os.environ["CONFERENCE_MYSQL_TEST_DSN"]
    with MySQLTaskConnection(dsn) as db:
        if db.execute("SHOW TABLES").fetchone():
            parser.error("test database must be empty")
    with tempfile.TemporaryDirectory() as root:
        store = TaskStore(Path(root) / "unused.sqlite", Path(root) / "storage", mysql_dsn=dsn)
        with ThreadPoolExecutor(max_workers=4) as pool:
            tasks = list(pool.map(lambda _: store.submit_file("smoke", "sample.txt", b"release Friday"), range(4)))
        assert len(set(tasks)) == 1
        task = store.claim("smoke-worker")
        assert task["task_id"] == tasks[0]
        assert store.renew(task["task_id"], "smoke-worker")
        store.finish(task["task_id"], MaterialProcessor(store).process(task), "smoke-worker")
        assert store.get_task(task["task_id"])["status"] == "succeeded"
        assert store.list_tasks("smoke", status="succeeded")["tasks"][0]["task_id"] == tasks[0]
        assert store.claim_index("smoke-index")["task_id"] == tasks[0]
        store.finish_index(task["task_id"], "smoke-index")

        with MySQLTaskConnection(dsn) as db:
            base = """INSERT INTO processing_tasks
                (task_id,meeting_id,status,stage,progress,input_path,input_kind,created_at,updated_at)
                VALUES (?,?,?,'queued',0,'','upload',?,?)"""
            with db.connection.cursor() as cursor:
                cursor.executemany(base.replace("?", "%s"), [
                    (f"seed{i}", f"meeting{i % 20}", "queued" if i % 3 else "failed", i, i)
                    for i in range(12000)
                ])
            first = store.list_tasks("meeting0", status="queued", limit=7)
            second = store.list_tasks("meeting0", status="queued", limit=7, cursor=first["next_cursor"])
            assert len({row["task_id"] for row in first["tasks"] + second["tasks"]}) == 14
            plans = {}
            for status, indexes in ((None, "tasks_meeting_page, tasks_meeting_status_page"),
                                    ("queued", "tasks_meeting_page, tasks_meeting_status_page")):
                sql, params, _ = task_page_query("meeting0", status, 30)
                baseline_sql = sql.replace("FROM processing_tasks", f"FROM processing_tasks IGNORE INDEX ({indexes})")
                before, baseline = measure(db, baseline_sql, params)
                after, indexed = measure(db, sql, params)
                assert before == after and after
                expected = "tasks_meeting_status_page" if status else "tasks_meeting_page"
                assert indexed["explain"]["key"] == expected, indexed
                plans[status or "all"] = {"without_index": baseline, "with_index": indexed}
            report = {"server": db.execute("SELECT VERSION()").fetchone()[0],
                      "seed_tasks": 12000, "task_lifecycle": "passed", "queries": plans}
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)


if __name__ == "__main__":
    main()
