import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from meeting_rag.agent_api import create_agent_app
from meeting_rag.processing import TaskStore
from meeting_rag.service import RagService
from meeting_rag.workspace_meta import WorkspaceMetaStore
from meeting_rag.sql_queries import (
    TASK_STATUS_SQL, encode_cursor,
    meeting_page_query, task_page_query,
)


class SQLQueryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = TaskStore(self.root / "tasks.db", self.root / "files")
        self.service = RagService(self.root / "rag.db", SimpleNamespace(identity="test"))
        with self.service.db:
            self.service.db.executemany(
                "INSERT INTO meetings(meeting_id,meeting_name,ready_version,status,updated_at) VALUES (?,?,?,?,?)",
                [("m" + str(i), "Meeting", None if i == 0 else "v", "failed" if i == 4 else "ready",
                  "2026-01-01 00:00:00") for i in range(5)])
        with self.store._connect() as db:
            db.executemany(
                "INSERT INTO processing_tasks(task_id,meeting_id,status,stage,progress,input_path,input_kind,created_at,updated_at) "
                "VALUES (?,?,?,'queued',0,'private-path','upload',1,1)",
                [("t" + str(i), "m1" if i < 5 else "m2", "queued" if i % 2 else "failed") for i in range(7)])

    def tearDown(self):
        self.service.close()
        self.tmp.cleanup()

    def test_meeting_ties_and_failed_old_ready_remain_visible(self):
        first = self.service.list_meetings(limit=2)
        second = self.service.list_meetings(limit=2, cursor=first["next_cursor"])
        self.assertEqual([r["meeting_id"] for r in first["meetings"] + second["meetings"]],
                         ["m4", "m3", "m2", "m1"])
        self.assertIsNone(second["next_cursor"])

    def test_filtered_library_pages_include_old_meetings(self):
        with self.service.db:
            self.service.db.executemany(
                "INSERT INTO meetings(meeting_id,meeting_name,ready_version,status,updated_at) VALUES (?,?,?,?,?)",
                [(f"old-{i:04}", f"项目会议 {i}", "v", "ready", "2025-01-01 00:00:00")
                 for i in range(1001)],
            )
        meta = WorkspaceMetaStore(self.root / "metadata.db")
        meta.update_meta("old-0000", starred=True, tags=["专项"])
        meta.update_meta("old-1000", archived=True)
        with TestClient(create_agent_app(self.service, object(), workspace_meta=meta)) as api:
            route = "/api/agent/meetings/page"
            params = {"limit": 50, "archived": "false", "date_from": "2025-01-01", "date_to": "2025-01-01"}
            seen = []
            while True:
                response = api.get(route, params=params)
                self.assertEqual(response.status_code, 200)
                page = response.json()
                seen.extend(row["meeting_id"] for row in page["meetings"])
                if not page["next_cursor"]:
                    break
                params["cursor"] = page["next_cursor"]
                self.assertEqual(api.get(route, params={**params, "archived": "true"}).status_code, 422)
            self.assertEqual(seen, [f"old-{i:04}" for i in range(999, -1, -1)])
            rare = api.get(route, params={"starred": "true", "tag": "专项", "archived": "false"}).json()
            self.assertEqual([row["meeting_id"] for row in rare["meetings"]], ["old-0000"])
            found = api.get(route, params={"q": "old-0000"}).json()
            self.assertEqual([row["meeting_id"] for row in found["meetings"]], ["old-0000"])
            self.assertIsNone(rare["next_cursor"])

    def test_task_filter_ties_empty_and_public_projection(self):
        first = self.store.list_tasks("m1", limit=2)
        second = self.store.list_tasks("m1", limit=2, cursor=first["next_cursor"])
        third = self.store.list_tasks("m1", limit=2, cursor=second["next_cursor"])
        self.assertEqual([r["task_id"] for p in [first, second, third] for r in p["tasks"]],
                         ["t4", "t3", "t2", "t1", "t0"])
        self.assertIsNone(third["next_cursor"])
        self.assertNotIn("input_path", first["tasks"][0])
        self.assertEqual([r["task_id"] for r in self.store.list_tasks("m1", status="queued")["tasks"]], ["t3", "t1"])
        self.assertEqual(self.store.list_tasks("missing"), {"tasks": [], "next_cursor": None})

    def test_cursor_scope_validation_and_parameter_binding(self):
        cursor = self.store.list_tasks("m1", limit=2)["next_cursor"]
        for args in [("m2", None), ("m1", "queued")]:
            with self.assertRaises(ValueError):
                self.store.list_tasks(args[0], status=args[1], cursor=cursor)
        for bad in ["garbage", "", encode_cursor(["tasks", "m1", None], [True, "t"]),
                    encode_cursor(["tasks", "m1", None], ["wrong-type", "t"])]:
            with self.assertRaises(ValueError):
                self.store.list_tasks("m1", cursor=bad)
        self.assertEqual(self.store.list_tasks("m1' OR 1=1 --")["tasks"], [])
        for bad in [0, 101, True]:
            with self.assertRaises(ValueError): self.service.list_meetings(limit=bad)
        with self.assertRaises(ValueError): self.store.list_tasks("m1", status="done")

    def test_newer_task_between_pages_does_not_repeat_previous_rows(self):
        first = self.store.list_tasks("m1", limit=2)
        self.store.submit_file("m1", "new.txt", b"new")
        second = self.store.list_tasks("m1", limit=2, cursor=first["next_cursor"])
        self.assertEqual([r["task_id"] for r in second["tasks"]], ["t2", "t1"])

    def test_index_migration_is_repeatable_and_preserves_existing_rows(self):
        # Simulate the existing schema with populated tables but no new indexes.
        with self.store._connect() as db:
            db.execute("DROP INDEX tasks_meeting_page")
            db.execute("DROP INDEX tasks_meeting_status_page")
        with self.service.db:
            self.service.db.execute("DROP INDEX meetings_visible_page")
        TaskStore(self.root / "tasks.db", self.root / "files")
        TaskStore(self.root / "tasks.db", self.root / "files")
        other = RagService(self.root / "rag.db", SimpleNamespace(identity="test"))
        try:
            self.assertEqual(len(other.list_meetings()["meetings"]), 4)
            self.assertEqual(self.store.get_task("t1")["status"], "queued")
            self.assertEqual(self.store.list_tasks("m1", status="queued")["tasks"][0]["task_id"], "t3")
        finally:
            other.close()

    def test_explain_uses_page_indexes_and_existing_status_primary_key(self):
        cursor = self.store.list_tasks("m1", limit=2)["next_cursor"]
        for status, expected in [(None, "tasks_meeting_page"), ("queued", "tasks_meeting_status_page")]:
            sql, params, _ = task_page_query("m1", status, 2, cursor if status is None else None)
            with self.store._connect() as db:
                plan = " ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql, params))
            self.assertIn(expected, plan)
            self.assertNotIn("TEMP B-TREE", plan)
        sql, params, _ = meeting_page_query(2, self.service.list_meetings(limit=2)["next_cursor"])
        plan = " ".join(r[3] for r in self.service.db.execute("EXPLAIN QUERY PLAN " + sql, params))
        self.assertIn("meetings_visible_page", plan)
        self.assertNotIn("TEMP B-TREE", plan)
        with self.store._connect() as db:
            plan = " ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + TASK_STATUS_SQL, ("t1",)))
        self.assertIn("sqlite_autoindex_processing_tasks_1", plan)

    def test_http_pagination_validation_and_legacy_contract(self):
        client = TestClient(create_agent_app(self.service, object(), processing_store=self.store))
        self.assertEqual(client.get("/api/agent/meetings/page", params={"limit": 2}).status_code, 200)
        self.assertEqual(len(client.get("/api/agent/meetings").json()["meetings"]), 4)
        response = client.get("/api/process/tasks", params={"meeting_id": "m1", "status": "queued", "limit": 1})
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.json()["next_cursor"])
        self.assertEqual(client.get("/api/process/tasks", params={"meeting_id": "m1", "status": "wrong"}).status_code, 422)
        self.assertEqual(client.get("/api/agent/meetings/page", params={"cursor": "bad"}).status_code, 422)
        self.assertEqual(client.get("/api/process/tasks/t1").status_code, 200)


if __name__ == "__main__":
    unittest.main()
