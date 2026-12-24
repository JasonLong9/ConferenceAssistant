import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient

from meeting_rag.agent_api import create_agent_app
from meeting_rag.decision_graph import DecisionGraphStore
from meeting_rag.workspace_meta import WorkspaceMetaStore


class DecisionGraphTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.dg = DecisionGraphStore(root / "decisions.sqlite3")
        self.meta = WorkspaceMetaStore(root / "meta.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_project_timeline_and_supersedes_chain(self):
        p = self.dg.create_project("星港数据中心", project_id="harbor")
        p_south = self.dg.create_project("南湾算力节点", project_id="south")
        self.dg.bind_meeting(p["project_id"], "h1", "2026-04-02", sequence_no=1)
        self.dg.bind_meeting(p["project_id"], "h2", "2026-04-09", sequence_no=2)
        self.dg.bind_meeting(p["project_id"], "h3", "2026-04-16", sequence_no=3)
        self.dg.bind_meeting(p_south["project_id"], "s1", "2026-04-16", sequence_no=1)

        d1 = self.dg.create_decision("harbor", "预算上限120万元", meeting_id="h1", topic_key="budget", status="active")
        d2 = self.dg.create_decision("harbor", "预算上限135万元", meeting_id="h2", topic_key="budget", status="active")
        d3 = self.dg.create_decision("harbor", "预算上限128万元", meeting_id="h3", topic_key="budget", status="active")
        d_prop = self.dg.create_decision("harbor", "建议提高至140万元", meeting_id="h3", topic_key="budget", status="proposed")
        d_south = self.dg.create_decision("south", "南湾预算上限90万元", meeting_id="s1", topic_key="budget", status="active")

        self.dg.add_relation("decision", d2["decision_id"], "supersedes", "decision", d1["decision_id"], reason="光纤施工延期")
        self.dg.add_relation("decision", d3["decision_id"], "supersedes", "decision", d2["decision_id"], reason="成本优化")
        self.dg.add_relation("decision", d3["decision_id"], "rejects", "decision", d_prop["decision_id"], reason="财务反对")

        # Cross-project linking must fail!
        with self.assertRaises(ValueError):
            self.dg.add_relation("decision", d3["decision_id"], "supersedes", "decision", d_south["decision_id"])

        active_h = self.dg.active_decisions("harbor")
        self.assertEqual([d["decision_id"] for d in active_h], [d3["decision_id"]])
        self.assertEqual(active_h[0]["supersedes_count"], 1)
        self.assertEqual(self.dg.get_decision(d1["decision_id"])["status"], "superseded")
        self.assertEqual(self.dg.get_decision(d_prop["decision_id"])["status"], "rejected")
        self.assertEqual(len(self.dg.active_decisions("south")), 1)

        tl = self.dg.decision_timeline(d3["decision_id"])
        self.assertEqual([d["decided_at"] for d in tl["decisions"]], ["2026-04-02", "2026-04-09", "2026-04-16", "2026-04-16"])
        self.assertEqual(len(tl["relations"]), 3)

    def test_idempotent_import_and_status_inference(self):
        self.dg.create_project("测试项目", project_id="p1")
        notes = [
            {"text": "正式决定采购预算为128万元", "segments": [1, 2]},
            {"text": "有人提议提前到5月18日，会议没有通过", "segments": [3]},
            {"text": "建议增加备用电源", "segments": [4]},
        ]
        first = self.dg.import_from_minutes("p1", "m1", "t1", notes, meeting_date="2026-04-16")
        self.assertEqual(len(first["added"]), 3)
        self.assertEqual(first["skipped"], 0)
        statuses = {d["status"] for d in first["added"]}
        self.assertEqual(statuses, {"active", "rejected", "proposed"})
        second = self.dg.import_from_minutes("p1", "m1", "t1", notes, meeting_date="2026-04-16")
        self.assertEqual(len(second["added"]), 0)
        self.assertEqual(second["skipped"], 3)

    def test_stalled_actions_across_three_meetings(self):
        self.dg.create_project("星港", project_id="harbor")
        for idx, (mid, dt) in enumerate((("m1", "2026-04-02"), ("m2", "2026-04-09"), ("m3", "2026-04-16")), 1):
            self.dg.bind_meeting("harbor", mid, dt, sequence_no=idx)
        a1 = self.meta.create_action("m1", "UPS电池整改", owner="林若冰", status="pending")
        a2 = self.meta.create_action("m2", "UPS电池整改", owner="林若冰", status="in_progress", related_item_id=a1["item_id"])
        self.meta.create_action("m3", "UPS电池整改", owner="林若冰", status="in_progress", related_item_id=a2["item_id"])
        # A completed chain across 3 meetings must NOT be flagged stalled.
        b1 = self.meta.create_action("m1", "验收方案", owner="周明轩", status="pending")
        b2 = self.meta.create_action("m2", "验收方案", owner="周明轩", status="in_progress", related_item_id=b1["item_id"])
        self.meta.create_action("m3", "验收方案", owner="周明轩", status="done", related_item_id=b2["item_id"])

        stalled = self.dg.stalled_actions(self.meta, project_id="harbor", min_meetings=3)
        self.assertEqual(len(stalled), 1)
        self.assertEqual(stalled[0]["title"], "UPS电池整改")
        self.assertEqual(stalled[0]["meeting_count"], 3)

    def test_ai_evolution_proposal_filters_invalid_endpoints(self):
        self.dg.create_project("P", project_id="p")
        d1 = self.dg.create_decision("p", "120万", decided_at="2026-04-02")
        d2 = self.dg.create_decision("p", "135万", decided_at="2026-04-09")
        fake_client = Mock()
        fake_client.complete_json.return_value = {
            "relations": [
                {"from_id": d2["decision_id"], "relation_type": "supersedes", "to_id": d1["decision_id"], "reason": "延期增预算", "confidence": 0.92},
                {"from_id": d1["decision_id"], "relation_type": "supersedes", "to_id": d2["decision_id"], "reason": "reversed date rejected", "confidence": 0.9},
                {"from_id": d2["decision_id"], "relation_type": "supersedes", "to_id": "missing", "reason": "bad", "confidence": 0.9},
                {"from_id": d2["decision_id"], "relation_type": "supersedes", "to_id": d2["decision_id"], "reason": "self", "confidence": 0.9},
            ]
        }
        res = self.dg.propose_evolution_relations(fake_client, "p", apply=True)
        self.assertEqual(len(res["proposals"]), 1)
        self.assertEqual(len(res["applied"]), 1)
        self.assertEqual(self.dg.get_decision(d1["decision_id"])["status"], "superseded")

    def test_decision_api_routes_end_to_end(self):
        class FakeService:
            db = Mock()

        app = create_agent_app(
            FakeService(), Mock(),
            graph_factory=lambda *a, **kw: None,
            workspace_meta=self.meta,
            decision_graph=self.dg,
        )
        client = TestClient(app)
        p = client.post("/api/decisions/projects", json={"name": "API测试项目"}).json()
        pid = p["project_id"]
        self.assertEqual(client.post(f"/api/decisions/projects/{pid}/meetings", json={"meeting_id": "m1", "meeting_date": "2026-04-02"}).status_code, 200)
        d1 = client.post("/api/decisions", json={"project_id": pid, "title": "旧决定", "meeting_id": "m1"}).json()
        d2 = client.post("/api/decisions", json={"project_id": pid, "title": "新决定", "decided_at": "2026-04-09"}).json()
        rel = client.post("/api/decisions/relations", json={"from_id": d2["decision_id"], "relation_type": "supersedes", "to_id": d1["decision_id"], "reason": "调整"})
        self.assertEqual(rel.status_code, 200)
        active = client.get(f"/api/decisions/active?project_id={pid}").json()["decisions"]
        self.assertEqual([x["decision_id"] for x in active], [d2["decision_id"]])
        tl = client.get(f"/api/decisions/{d2['decision_id']}/timeline")
        self.assertEqual(tl.status_code, 200)
        self.assertEqual(len(tl.json()["decisions"]), 2)
        self.assertEqual(client.delete(f"/api/decisions/projects/{pid}").status_code, 204)
        self.assertEqual(client.get(f"/api/decisions/{d2['decision_id']}/timeline").status_code, 404)

    def test_query_intent_detection(self):
        self.assertEqual(self.dg.query_intent("当前仍然有效的决定有哪些？"), "active_decisions")
        self.assertEqual(self.dg.query_intent("这个项目最初为什么采用A方案，后来为什么改成B？"), "evolution_timeline")
        self.assertEqual(self.dg.query_intent("哪些待办连续三次会议都没有完成？"), "stalled_actions")
        self.assertIsNone(self.dg.query_intent("今天天气怎么样？"))

    def test_status_recovery_and_scope(self):
        from meeting_rag.decision_graph import _infer_decision_status
        self.assertEqual(_infer_decision_status("设备预算待确认"), "proposed")
        self.dg.create_project("P", project_id="p")
        self.dg.create_project("Q", project_id="q")
        self.dg.bind_meeting("p", "m1", "2026-04-01")
        with self.assertRaises(ValueError):
            self.dg.bind_meeting("q", "m1", "2026-04-01")
        older = self.dg.create_decision("p", "预算100万", meeting_id="m1", decided_at="2026-04-01")
        newer = self.dg.create_decision("p", "预算120万", decided_at="2026-04-02")
        proposal = self.dg.create_decision("p", "预算待确认", status="proposed")
        self.dg.create_decision("p", "搬迁三楼", meeting_id="m1")
        with self.assertRaises(ValueError):
            self.dg.add_relation("decision", proposal["decision_id"], "supersedes", "decision", older["decision_id"])
        relation = self.dg.add_relation("decision", newer["decision_id"], "supersedes", "decision", older["decision_id"])
        with self.assertRaises(ValueError):
            self.dg.add_relation("decision", older["decision_id"], "supersedes", "decision", newer["decision_id"])
        self.assertEqual(self.dg.get_decision(older["decision_id"])["status"], "superseded")
        self.dg.update_decision(newer["decision_id"], status="proposed")
        self.assertEqual(self.dg.get_decision(older["decision_id"])["status"], "active")
        self.assertFalse(self.dg.list_relations(project_id="p")[0]["effective"])
        self.dg.update_decision(newer["decision_id"], status="active")
        self.dg.delete_relation(relation["relation_id"])
        self.assertEqual(self.dg.get_decision(older["decision_id"])["status"], "active")
        answer = self.dg.answer_structured_query("当前有效的预算决定有哪些？", meeting_ids=("m1",))
        self.assertIn("预算100万", answer["answer"])
        self.assertNotIn("搬迁", answer["answer"])
        self.assertIsNone(answer["citation_checks"][0]["semantic_support"])
        for question in ("请列出本次选定会议中当前仍然有效的所有决定有哪些？",
                         "当前有效的全部决定有哪些？", "目前有效的各项决定有哪些？"):
            with self.subTest(question=question):
                answer = self.dg.answer_structured_query(question, meeting_ids=("m1",))
                self.assertIn("预算100万", answer["answer"])
                self.assertIn("搬迁三楼", answer["answer"])

    def test_original_text_locations_and_manual_edits(self):
        from meeting_rag.processing import TaskStore
        store = TaskStore(Path(self.tmp.name) / "processing.sqlite3", Path(self.tmp.name) / "storage")
        tid = store.submit_file("m1", "sample.txt", "批准预算100万元".encode())
        store.claim("test")
        store.finish(tid, {"meeting_id": "m1", "segments": [{"text": "批准预算100万元", "line_start": 1, "line_end": 1}],
                           "minutes": {"决定": [{"text": "批准预算100万元", "segments": [0]}]}}, "test")
        self.dg.create_project("P", project_id="p")
        self.dg.import_from_minutes("p", "m1", tid, [{"text": "批准预算100万元", "segments": [0]}])
        service = Mock()
        service.db.execute.return_value.fetchone.return_value = ("测试会议",)
        app = create_agent_app(service, Mock(), processing_store=store, decision_graph=self.dg)
        client = TestClient(app)
        body = client.post("/api/agent/ask", json={"question": "当前有效的决定有哪些？", "meeting_id": "m1"}).json()
        self.assertEqual(body["sources"][0]["line_start"], 1)
        self.assertEqual(body["sources"][0]["task_id"], tid)
        self.assertEqual(body["sources"][0]["content"], "批准预算100万元")
        item = self.dg.active_decisions("p")[0]
        self.dg.update_decision(item["decision_id"], title="批准预算200万元")
        updated = client.post("/api/agent/ask", json={"question": "当前有效的决定有哪些？", "meeting_id": "m1"}).json()
        self.assertNotIn("line_start", updated["sources"][0])
        self.assertIsNone(updated["claims"][0]["semantic_support"])

    def test_structured_query_wired_into_agent_ask_with_scope_filter(self):
        class FakeService:
            db = Mock()

        self.dg.create_project("星港", project_id="harbor")
        self.dg.bind_meeting("harbor", "m1", "2026-04-02", sequence_no=1)
        self.dg.bind_meeting("harbor", "m2", "2026-04-09", sequence_no=2)
        d1 = self.dg.create_decision("harbor", "预算120万", meeting_id="m1", source_task_id="t1", source_segments=[0])
        d2 = self.dg.create_decision("harbor", "预算135万", meeting_id="m2", source_task_id="t2", source_segments=[1])
        self.dg.add_relation("decision", d2["decision_id"], "supersedes", "decision", d1["decision_id"], reason="延期")

        app = create_agent_app(
            FakeService(), Mock(),
            graph_factory=lambda *a, **kw: None,
            workspace_meta=self.meta,
            decision_graph=self.dg,
        )
        client = TestClient(app)
        resp = client.post("/api/agent/ask", json={"question": "当前仍然有效的决定有哪些？"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "answered")
        self.assertEqual(body["evidence_reason"], "decision_graph")
        self.assertIn("预算135万", body["answer"])
        self.assertEqual(body["sources"][0]["task_id"], "t2")
        # Evolution timeline query also hits decision_graph directly
        tl_resp = client.post("/api/agent/ask", json={"question": "这个项目最初为什么改成135万？"})
        self.assertEqual(tl_resp.status_code, 200)
        self.assertEqual(tl_resp.json()["evidence_reason"], "decision_graph")
        self.assertIn("延期", tl_resp.json()["answer"])
        # Out-of-scope allowed_meeting_ids must return None (never leak!)
        self.assertIsNone(self.dg.answer_structured_query(
            "当前仍然有效的决定有哪些？", self.meta, allowed_meeting_ids=frozenset({"other"})
        ))

    def test_stalled_actions_continuity_negative_cases_and_scale_past_500(self):
        self.dg.create_project("甲项目", project_id="proj-a")
        self.dg.create_project("乙项目", project_id="proj-b")
        for idx, (mid, dt) in enumerate(
            (("a1", "2026-04-01"), ("a2", "2026-04-08"), ("a3", "2026-04-15"), ("a4", "2026-04-22"), ("a5", "2026-04-29")),
            1,
        ):
            self.dg.bind_meeting("proj-a", mid, dt, sequence_no=idx)
        self.dg.bind_meeting("proj-b", "b1", "2026-04-01", sequence_no=1)
        self.dg.bind_meeting("proj-b", "b2", "2026-04-08", sequence_no=2)

        # Negative 1: Non-consecutive meetings 1/3/5 must NOT alert.
        g1 = self.meta.create_action("a1", "非连续事项135", owner="张三", status="pending")
        g2 = self.meta.create_action("a3", "非连续事项135", owner="张三", status="in_progress", related_item_id=g1["item_id"])
        self.meta.create_action("a5", "非连续事项135", owner="张三", status="pending", related_item_id=g2["item_id"])

        # Negative 2: Non-consecutive meetings 1/2/4 must NOT alert.
        h1 = self.meta.create_action("a1", "非连续事项124", owner="李四", status="pending")
        h2 = self.meta.create_action("a2", "非连续事项124", owner="李四", status="pending", related_item_id=h1["item_id"])
        self.meta.create_action("a4", "非连续事项124", owner="李四", status="pending", related_item_id=h2["item_id"])

        # Negative 3: Unrelated unlinked actions in consecutive meetings 1/2/3 must NOT alert.
        self.meta.create_action("a1", "独立任务甲", owner="王五", status="pending")
        self.meta.create_action("a2", "独立任务乙", owner="王五", status="pending")
        self.meta.create_action("a3", "独立任务丙", owner="王五", status="pending")

        # Negative 4: Cross-project linked group spanning 3 meetings (2 in proj-a, 1 in proj-b) must NOT alert.
        x1 = self.meta.create_action("a1", "跨项目关联任务", owner="赵六", status="pending")
        x2 = self.meta.create_action("a2", "跨项目关联任务", owner="赵六", status="pending", related_item_id=x1["item_id"])
        self.meta.create_action("b1", "跨项目关联任务", owner="赵六", status="pending", related_item_id=x2["item_id"])

        # Negative 5: >500 noise actions (all pending) must not truncate the real stalled chain!
        for i in range(520):
            self.meta.create_action("a1", f"常规噪声待办-{i}", owner="系统", status="pending")

        # Positive: Consecutive 1/2/3 plus non-consecutive 5 -> alerts with exact 3-meeting streak [a1, a2, a3].
        s1 = self.meta.create_action("a1", "真实连续滞留项", owner="林若冰", status="pending")
        s2 = self.meta.create_action("a2", "真实连续滞留项", owner="林若冰", status="in_progress", related_item_id=s1["item_id"])
        s3 = self.meta.create_action("a3", "真实连续滞留项", owner="林若冰", status="in_progress", related_item_id=s2["item_id"])
        self.meta.create_action("a5", "真实连续滞留项", owner="林若冰", status="pending", related_item_id=s3["item_id"])

        stalled_a = self.dg.stalled_actions(self.meta, project_id="proj-a", min_meetings=3)
        self.assertEqual([row["title"] for row in stalled_a], ["真实连续滞留项"])
        self.assertEqual(stalled_a[0]["project_id"], "proj-a")
        self.assertEqual(stalled_a[0]["meeting_count"], 3)
        self.assertEqual([m["meeting_id"] for m in stalled_a[0]["meetings"]], ["a1", "a2", "a3"])

        # project_id=None still isolates by project and finds the exact same single alert.
        stalled_all = self.dg.stalled_actions(self.meta, min_meetings=3)
        self.assertEqual([row["title"] for row in stalled_all], ["真实连续滞留项"])

        # Completing an item in the chain removes the alert.
        self.meta.update_action(s3["item_id"], status="done")
        self.assertEqual(self.dg.stalled_actions(self.meta, project_id="proj-a", min_meetings=3), [])
        # Re-open and verify permission scoping in answer_structured_query.
        self.meta.update_action(s3["item_id"], status="in_progress")
        ans = self.dg.answer_structured_query(
            "甲项目有哪些待办连续未完成？", self.meta, allowed_meeting_ids=frozenset({"a1", "a2", "a3", "a5"})
        )
        self.assertIsNotNone(ans)
        self.assertIn("真实连续滞留项", ans["answer"])
        # Missing even one meeting permission hides the chain instead of leaking it.
        self.assertIsNone(self.dg.answer_structured_query(
            "甲项目有哪些待办连续未完成？", self.meta, allowed_meeting_ids=frozenset({"a1", "a2"})
        ))
        # Naming a different project filters it out.
        self.assertIsNone(self.dg.answer_structured_query(
            "乙项目有哪些待办连续未完成？", self.meta, allowed_meeting_ids=frozenset({"a1", "a2", "a3", "a5"})
        ))


if __name__ == "__main__":
    unittest.main()
