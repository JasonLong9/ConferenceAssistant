import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from meeting_rag.agent_api import create_agent_app
from meeting_rag.exporters import export_docx, export_pdf
from meeting_rag.processing import TaskStore
from meeting_rag.workspace_meta import WorkspaceMetaStore


class FakeDB:
    def execute(self, sql, params=()):
        meeting = params[0] if params else None
        if "meeting_name" in sql:
            return FakeCursor(FakeRow(("示例会议",)) if meeting in {"m1", "m2"} else None)
        return FakeCursor(FakeRow((1,)) if meeting in {"m1", "m2"} else None)


class FakeRow:
    def __init__(self, values):
        self.values = values

    def __getitem__(self, index):
        return self.values[index]


class FakeCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class WorkspaceFeaturesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = TaskStore(root / "jobs.sqlite3", root / "storage")
        self.meta = WorkspaceMetaStore(root / "meta.sqlite3")
        rows = [
            {"meeting_id": "m1", "meeting_name": "周一例会", "status": "ready", "updated_at": "2026-12-10 09:00:00.000000"},
            {"meeting_id": "m2", "meeting_name": "财务评审", "status": "ready", "updated_at": "2026-12-20 15:00:00.000000"},
        ]
        self.service = SimpleNamespace(
            db=FakeDB(),
            list_meetings=lambda limit=50, cursor=None, query=None: {
                "meetings": [r for r in rows if not query or query in r["meeting_name"]],
                "next_cursor": None,
            },
            delete_meeting=lambda mid: mid in {"m1", "m2"},
        )
        self.api = TestClient(create_agent_app(
            self.service, object(), processing_store=self.store, workspace_meta=self.meta
        ))

    def _seed_task_result(self, meeting_id="m1", content=b"line1\nline2"):
        tid = self.store.submit_file(meeting_id, "notes.txt", content)
        self.store.claim("worker")
        payload = {
            "meeting_id": meeting_id,
            "transcript": "市场部下周五提交报告\n设计部月底提交图册",
            "segments": [
                {"text": "市场部下周五提交报告", "start": 0.0, "end": 5.0, "speaker_id": "Speaker_1"},
                {"text": "设计部月底提交图册", "start": 5.0, "end": 10.0, "speaker_id": "Speaker_2"},
            ],
            "summary_kind": "ai",
            "summary": "示例摘要",
            "minutes": {
                "要点": [{"text": "讨论了季度安排", "segments": [0]}],
                "决定": [{"text": "按期推进方案", "segments": [0, 1]}],
                "待办": [{"text": "市场部下周五提交报告", "segments": [0]}],
            },
            "minutes_coverage": {"batches": 1, "incomplete": []},
            "index_status": "ready",
        }
        self.store.finish(tid, payload, "worker")
        return tid, Path(self.store.get_task(tid)["result_path"])

    def test_meeting_archive_star_tags_and_date_filters(self):
        r = self.api.patch("/api/agent/meetings/m2/meta", json={
            "starred": True, "archived": True, "tags": ["财务", "Q4", "财务"],
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["tags"], ["财务", "Q4"])
        self.assertEqual(self.api.get("/api/agent/meetings/tags").json()["tags"], ["Q4", "财务"])

        active = self.api.get("/api/agent/meetings/page?archived=false").json()["meetings"]
        self.assertEqual([m["meeting_id"] for m in active], ["m1"])
        archived = self.api.get("/api/agent/meetings/page?archived=true&starred=true&tag=财务").json()["meetings"]
        self.assertEqual([m["meeting_id"] for m in archived], ["m2"])
        ranged = self.api.get("/api/agent/meetings/page?date_from=2026-12-15&date_to=2026-12-21").json()["meetings"]
        self.assertEqual([m["meeting_id"] for m in ranged], ["m2"])

    def test_action_center_crud_and_idempotent_import(self):
        tid, _ = self._seed_task_result("m1")
        imp1 = self.api.post(f"/api/actions/import/{tid}")
        self.assertEqual(imp1.status_code, 200)
        self.assertEqual((imp1.json()["added"], imp1.json()["skipped"]), (1, 0))
        self.assertEqual(imp1.json()["items"][0]["owner"], "市场部")

        imp2 = self.api.post(f"/api/actions/import/{tid}")
        self.assertEqual((imp2.json()["added"], imp2.json()["skipped"]), (0, 1))

        created = self.api.post("/api/actions", json={
            "meeting_id": "m1", "title": "发送会议纪要", "owner": "张三", "due_date": "2026-12-25",
        })
        self.assertEqual(created.status_code, 200)
        item_id = created.json()["item_id"]

        updated = self.api.patch(f"/api/actions/{item_id}", json={"status": "done", "owner": "李四"})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["status"], "done")
        self.assertEqual(updated.json()["owner"], "李四")

        done_items = self.api.get("/api/actions?status=done").json()["items"]
        self.assertEqual([a["item_id"] for a in done_items], [item_id])
        self.assertEqual(self.api.delete(f"/api/actions/{item_id}").status_code, 204)
        self.assertEqual(self.api.delete(f"/api/actions/{item_id}").status_code, 404)

    def test_invalid_dates_and_like_wildcards_are_handled_safely(self):
        # Invalid calendar dates return 422 instead of silently passing regex.
        self.assertEqual(
            self.api.post("/api/actions", json={"title": "任务", "due_date": "2026-02-30"}).status_code,
            422,
        )
        self.assertEqual(
            self.api.get("/api/agent/meetings/page?date_from=2026-13-01").status_code,
            422,
        )
        self.assertEqual(
            self.api.get("/api/agent/meetings/page?date_from=2026-12-20&date_to=2026-12-10").status_code,
            422,
        )
        # Wildcards in search query match literally, not all rows.
        self.api.post("/api/actions", json={"title": "普通待办", "owner": "市场部"})
        self.api.post("/api/actions", json={"title": "完成100%测试", "owner": "测试组"})
        hits = self.api.get("/api/actions?q=100%25").json()["items"]
        self.assertEqual(len(hits), 1)
        self.assertIn("100%", hits[0]["title"])
        # all_tags includes tags from archived meetings too.
        self.api.patch("/api/agent/meetings/m2/meta", json={"archived": True, "tags": ["归档标签"]})
        self.assertIn("归档标签", self.api.get("/api/agent/meetings/tags").json()["tags"])

    def test_cross_meeting_action_progress_and_evidence_version(self):
        tid, _ = self._seed_task_result("m1")
        first = self.api.post(f"/api/actions/import/{tid}").json()["items"][0]
        self.assertEqual(first["source_task_id"], tid)
        second = self.api.post("/api/actions", json={"meeting_id": "m2", "title": "复查报告",
                               "owner": "市场部", "related_item_id": first["item_id"], "due_date": "2026-01-01"}).json()
        self.assertEqual(first["group_id"], second["group_id"])
        group = self.api.get("/api/actions/summary?today=2026-01-02").json()["linked_groups"][0]
        self.assertEqual((group["meeting_ids"], group["overdue"], group["pending"]), (["m1", "m2"], 1, 2))
        response = self.api.patch(f"/api/actions/{second['item_id']}", json={"status": "done", "progress_note": "已复查"})
        self.assertEqual(response.status_code, 200)
        progress = self.api.get(f"/api/actions/{first['item_id']}/progress").json()
        self.assertEqual(len(progress["items"]), 2)
        self.assertEqual(progress["events"][0]["note"], "已复查")
        self.assertEqual(progress["events"][0]["details"]["before"]["status"], "pending")
        self.assertEqual(progress["events"][0]["details"]["after"]["status"], "done")
        self.assertEqual(progress["counts"]["done"], 1)
        edited = self.api.patch(f"/api/actions/{first['item_id']}", json={"title": "人工改写"}).json()
        self.assertEqual((edited["source_task_id"], edited["source_segments"]), (None, []))
        detached = self.api.patch(f"/api/actions/{second['item_id']}", json={"unlink": True}).json()
        self.assertNotEqual(detached["group_id"], first["group_id"])
        self.assertEqual(detached["status"], "done")
        self.assertEqual(self.api.get(f"/api/actions/{second['item_id']}/progress").json()["events"][0]["change_kind"], "unlinked")
        self.api.delete(f"/api/actions/{second['item_id']}")
        self.assertEqual(self.api.get("/api/actions/summary").json()["linked_groups"], [])

    def test_cross_meeting_overview_uses_each_original_version(self):
        first, _ = self._seed_task_result("m1")
        second, _ = self._seed_task_result("m2")
        response = self.api.post("/api/agent/ask", json={"meeting_ids": ["m2", "m1"],
                                 "question": "分别总结这两场会议的会后安排和待办事项。"})
        self.assertEqual(response.status_code, 200)
        answer = response.json()
        self.assertEqual(answer["status"], "answered")
        self.assertEqual({(source["meeting_id"], source["task_id"]) for source in answer["sources"]},
                         {("m1", first), ("m2", second)})

    def test_edit_minutes_preserves_transcript_and_exports_docx_and_pdf(self):
        tid, path = self._seed_task_result("m1")
        edit = self.api.put(f"/api/process/tasks/{tid}/minutes", json={
            "minutes": {
                "要点": [{"text": "人工修订要点", "segments": [0]}],
                "决定": [{"text": "人工修订决定", "segments": [0, 1]}],
                "待办": [{"text": "市场部按时汇报", "segments": [0]}],
            }
        })
        self.assertEqual(edit.status_code, 200)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["transcript"], "市场部下周五提交报告\n设计部月底提交图册")
        self.assertEqual(saved["minutes"]["要点"][0]["text"], "人工修订要点")
        self.assertTrue(saved["minutes_coverage"]["edited"])
        self.assertEqual(saved["minutes"]["决定"][0]["segments"], [])
        self.assertTrue(saved["minutes"]["决定"][0]["manual"])
        self.assertEqual(saved["source_minutes"]["待办"][0]["text"], "市场部下周五提交报告")

        docx_bytes = export_docx("示例会议", saved, include_transcript=True)
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("人工修订要点", xml)
            self.assertIn("市场部下周五提交报告", xml)

        res_docx = self.api.get(f"/api/process/tasks/{tid}/export?format=docx&include_transcript=true")
        self.assertEqual(res_docx.status_code, 200)
        self.assertTrue(res_docx.content.startswith(b"PK"))

        try:
            pdf_bytes = export_pdf("示例会议", saved, include_transcript=True)
        except RuntimeError:
            self.skipTest("headless browser unavailable")
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertGreater(len(pdf_bytes), 1000)

    def test_version_questions_and_manual_edits_never_use_other_version_or_false_reference(self):
        old, _ = self._seed_task_result()
        new, path = self._seed_task_result(content=b"revision")
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["segments"][0]["text"] = "市场部周二提交报告"
        payload["minutes"]["待办"][0]["text"] = "市场部周二提交报告"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        question = "有哪些待办事项和负责人？"
        def ask(task):
            response = self.api.post("/api/agent/ask", json={"meeting_id": "m1", "task_id": task, "question": question})
            self.assertEqual(response.status_code, 200)
            return response.json()
        self.assertIn("下周五", ask(old)["answer"])
        self.assertIn("周二", ask(new)["answer"])
        edit = self.api.put(f"/api/process/tasks/{old}/minutes", json={
            "minutes": {"待办": [{"text": "市场部周三休假", "segments": [0]}]}
        })
        self.assertEqual(edit.json()["minutes"]["待办"][0]["segments"], [])
        self.assertIn("下周五", ask(old)["answer"])
        self.assertNotIn("休假", ask(old)["answer"])
        other = self.api.post("/api/agent/ask", json={"meeting_id": "m2", "task_id": old, "question": question})
        self.assertEqual(other.status_code, 404)
        history = self.api.get("/api/agent/history", params={"meeting_id": "m1", "task_id": new}).json()["turns"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["task_id"], new)


if __name__ == "__main__":
    unittest.main()
