"""Compare exact production SELECTs before/after indexes in disposable synthetic DBs.

No production path is accepted. Only the optional JSON report is persisted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import sqlite3
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from meeting_rag.processing import TaskStore
from meeting_rag.service import RagService
from meeting_rag.sql_queries import (
    MEETING_INDEXES, TASK_INDEXES, TASK_STATUS_SQL, encode_cursor,
    meeting_page_query, task_page_query,
)


def measure(db, sql, params, repeats):
    plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql, params)]
    expected = [tuple(r) for r in db.execute(sql, params).fetchall()]
    for _ in range(3):
        db.execute(sql, params).fetchall()
    timings = []
    for _ in range(repeats):
        started = time.perf_counter_ns()
        rows = [tuple(r) for r in db.execute(sql, params).fetchall()]
        timings.append((time.perf_counter_ns() - started) / 1e6)
        if rows != expected:
            raise AssertionError("unstable SELECT result")
    return {"plan": plan, "median_ms": statistics.median(timings),
            "p95_ms": sorted(timings)[math.ceil(.95 * repeats) - 1],
            "row_count": len(expected),
            "result_sha256": hashlib.sha256(json.dumps(expected, ensure_ascii=False).encode()).hexdigest()}


def write_cost(db, repeats):
    """Identical insert + status-update batches, rolled back outside the timer."""
    values = [(f"write-{i}", "meeting-0000", "queued", "queued", 0, "synthetic", "upload", i, i)
              for i in range(200)]
    timings = []
    for _ in range(repeats):
        db.execute("BEGIN")
        try:
            start = time.perf_counter_ns()
            db.executemany("INSERT INTO processing_tasks(task_id,meeting_id,status,stage,progress,input_path,input_kind,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)", values)
            db.executemany("UPDATE processing_tasks SET status='running' WHERE task_id=?",
                           [(row[0],) for row in values])
            timings.append((time.perf_counter_ns() - start) / 1e6)
        finally:
            db.rollback()
    return {"batch_rows": 200, "median_ms": statistics.median(timings),
            "p95_ms": sorted(timings)[math.ceil(.95 * repeats) - 1],
            "includes": "200 inserts and 200 status updates; rollback/commit/fsync excluded"}


def benchmark(task_count=50000, meeting_count=10000, repeats=40):
    if task_count < 1000 or meeting_count < 100 or repeats < 5:
        raise ValueError("use at least 1000 tasks, 100 meetings and 5 repeats")
    with tempfile.TemporaryDirectory(prefix="conference-sql-") as tmp:
        root = Path(tmp)
        store = TaskStore(root / "tasks.db", root / "files")
        service = RagService(root / "rag.db", SimpleNamespace(identity="synthetic-sql-only"))
        try:
            # Keep existing PK/UNIQUE indexes and chunk_snapshot: only new indexes are removed.
            with store._connect() as tasks:
                for name in ("tasks_meeting_page", "tasks_meeting_status_page"):
                    tasks.execute("DROP INDEX " + name)
                for name in ("meetings_visible_page",):
                    service.db.execute("DROP INDEX " + name)
                service.db.commit()
                with service.db:
                    service.db.executemany(
                        "INSERT INTO meetings(meeting_id,meeting_name,ready_version,status,updated_at) VALUES (?,?,?,?,?)",
                        [(f"meeting-{i:06d}", "Synthetic meeting", "v" if i % 10 == 0 else None,
                          "ready" if i % 10 == 0 else "indexing", f"2026-01-{i % 28 + 1:02d} 00:00:00")
                         for i in range(meeting_count)])
                tasks.execute("BEGIN")
                tasks.executemany(
                    "INSERT INTO processing_tasks(task_id,meeting_id,status,stage,progress,input_path,input_kind,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    [(f"task-{i:08d}", "meeting-0000" if i % 2 == 0 else f"meeting-{i % 100:04d}",
                      ("succeeded", "failed", "running", "queued")[(i // 2) % 4], "synthetic", 0,
                      "synthetic", "upload", float(i // 3), float(i // 3)) for i in range(task_count)])
                tasks.commit()
                # An existing row anchors the same deep page for OFFSET and keyset.
                offset = task_count // 5
                anchor = tasks.execute("SELECT created_at,task_id FROM processing_tasks WHERE meeting_id=? ORDER BY created_at DESC,task_id DESC LIMIT 1 OFFSET ?",
                                       ("meeting-0000", offset - 1)).fetchone()
                cursor = encode_cursor(["tasks", "meeting-0000", None], list(anchor))
                meeting_anchor = service.db.execute("SELECT updated_at,meeting_id FROM meetings WHERE ready_version IS NOT NULL ORDER BY updated_at DESC,meeting_id DESC LIMIT 1 OFFSET ?",
                                                    (meeting_count // 20,)).fetchone()
                mc = encode_cursor(["meetings"], list(meeting_anchor))
                queries = {
                    "meetings_first_page": (service.db, *meeting_page_query(50)[:2]),
                    "meetings_cursor_page": (service.db, *meeting_page_query(50, mc)[:2]),
                    "tasks_meeting_first_page": (tasks, *task_page_query("meeting-0000", limit=50)[:2]),
                    "tasks_status_first_page": (tasks, *task_page_query("meeting-0000", "queued", 50)[:2]),
                    "tasks_cursor_deep_page": (tasks, *task_page_query("meeting-0000", limit=50, cursor=cursor)[:2]),
                    "tasks_offset_deep_page": (tasks, "SELECT task_id,meeting_id,status,stage,progress,created_at,updated_at FROM processing_tasks WHERE meeting_id=? ORDER BY created_at DESC,task_id DESC LIMIT ? OFFSET ?", ("meeting-0000", 51, offset)),
                    "task_status_primary_key_control": (tasks, TASK_STATUS_SQL, (f"task-{task_count // 2:08d}",)),
                }
                def snapshot():
                    return {name: measure(db, sql, params, repeats) for name, (db, sql, params) in queries.items()}
                before = snapshot()
                writes_before = write_cost(tasks, repeats)
                page_size = tasks.execute("PRAGMA page_size").fetchone()[0]
                pages_before = tasks.execute("PRAGMA page_count").fetchone()[0]
                start = time.perf_counter_ns()
                for sql in TASK_INDEXES:
                    tasks.execute(sql)
                for sql in MEETING_INDEXES:
                    service.db.execute(sql)
                service.db.commit()
                migration_ms = (time.perf_counter_ns() - start) / 1e6
                pages_after = tasks.execute("PRAGMA page_count").fetchone()[0]
                after = snapshot()
                writes_after = write_cost(tasks, repeats)
                results = {}
                for name, (_, sql, params) in queries.items():
                    same = before[name]["result_sha256"] == after[name]["result_sha256"]
                    if not same:
                        raise AssertionError(f"index changed results: {name}")
                    results[name] = {"sql": sql, "params": params, "before": before[name], "after": after[name],
                                     "results_identical": same,
                                     "median_speedup": before[name]["median_ms"] / after[name]["median_ms"]}
                if after["tasks_cursor_deep_page"]["result_sha256"] != after["tasks_offset_deep_page"]["result_sha256"]:
                    raise AssertionError("cursor and offset pages differ")
                return {
                    "generated_at_utc": datetime.now(timezone.utc).isoformat(),
                    "environment": {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                                    "platform": platform.platform(), "journal_mode": tasks.execute("PRAGMA journal_mode").fetchone()[0]},
                    "dataset": {"synthetic": True, "tasks": task_count, "meetings": meeting_count,
                                "visible_meetings": (meeting_count + 9) // 10, "hot_meeting_task_fraction": .5,
                                "deep_offset": offset},
                    "method": {"repeats": repeats, "warmups": 3, "timer": "perf_counter_ns",
                               "scope": "SQL execution and fetchall; excludes HTTP, connection setup, ASR and models",
                               "cache": "warm SQLite/OS cache; no cold-cache or concurrent-load claim",
                               "analyze": False},
                    "indexes": list(MEETING_INDEXES + TASK_INDEXES), "migration_ms": migration_ms,
                    "task_db_added_pages_bytes": (pages_after - pages_before) * page_size,
                    "write_cost": {"before": writes_before, "after": writes_after},
                    "queries": results,
                    "limitations": ["Synthetic distributions are not production benchmarks.",
                                    "Two task indexes add storage and status-update work.",
                                    "Task ID lookup already has a primary-key index; speed changes there are noise.",
                                    "Pagination is a live view, not a frozen snapshot or authorization boundary."]}
        finally:
            service.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=int, default=50000)
    parser.add_argument("--meetings", type=int, default=10000)
    parser.add_argument("--repeats", type=int, default=40)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = benchmark(args.tasks, args.meetings, args.repeats)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        # Preserve previous evidence: choose a new output name for a new run.
        with args.output.open("x", encoding="utf-8") as out:
            json.dump(report, out, ensure_ascii=False, indent=2)
            out.write("\n")
    for name, row in report["queries"].items():
        print(f"{name}: {row['before']['median_ms']:.4f} -> {row['after']['median_ms']:.4f} ms; {row['median_speedup']:.2f}x")
    print("All before/after results identical; deep cursor/offset pages identical.")


if __name__ == "__main__":
    main()
