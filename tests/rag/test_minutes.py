import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from meeting_rag.agent_api import create_agent_app
from meeting_rag.minutes import (_extract_batch, _review_resolutions, _verify_resolution_group, generate, local_highlights,
                                 cross_overview_section, overview_answer, overview_section, summarize)
from meeting_rag.processing import TaskStore, MaterialProcessor, run_worker


class BatchMinutesTests(unittest.TestCase):
    def test_dedupe_actions_preserves_contained_details_and_sources(self):
        from meeting_rag.minutes import _dedupe_actions
        smaller = {"text": "市场部提交季度推广工作方案", "segments": [8, 9]}
        larger = {"text": "市场部提交季度推广工作方案并附上预算明细", "segments": [9, 10, 11, 12, 13]}
        other = {"text": "设计部提交季度推广工作方案", "segments": [9]}
        actual = _dedupe_actions([smaller, larger, other])
        self.assertEqual(len(actual), 2)
        self.assertIn({"text": larger["text"], "segments": [8, 9, 10, 11, 12, 13]}, actual)
        self.assertIn(other, actual)
        self.assertEqual(smaller["segments"], [8, 9])
    def test_final_categories_reject_unconfirmed_options_and_keep_confirmed_delegation(self):
        from meeting_rag.minutes import _final_resolution_categories
        options = {"text": "新产品考虑采用另一种材料，具体方案尚待讨论", "segments": [1]}
        report = {"text": "下次会议由业务部提交验收报告", "segments": [2]}
        confirmed = {"text": "本次会议决定下次会议提交正式验收报告", "segments": [3]}
        sections = {"决定": [options, report, confirmed], "待办": [], "要点": []}
        _final_resolution_categories(sections)
        self.assertEqual(sections["决定"], [confirmed])
        self.assertEqual(sections["待办"], [report])
        self.assertEqual(sections["要点"], [options])

    def test_agenda_closure_requires_both_title_and_explicit_outcome(self):
        from meeting_rag.minutes import _review_agenda_closures
        rows = [{"text": "案由：公共设施年度报告"}] + [{"text": "委员讨论"} for _ in range(52)]
        rows[45]["text"] = "请将各项建议提交分工小组讨论"
        rows[48]["text"] = "好谢谢大家"
        client = Mock()
        client.complete_json.return_value = {"决定": [
            {"内容": "公共设施年度报告通过", "依据": [1, 49], "议题原话": "公共设施年度报告", "原话": "好谢谢大家"}
        ], "待办": [
            {"内容": "将公共设施年度报告相关建议提交分工小组讨论", "依据": [1, 46], "议题原话": "公共设施年度报告", "原话": "提交分工小组讨论"},
            {"内容": "缺少议题依据", "依据": [46], "议题原话": "公共设施年度报告", "原话": "提交分工小组讨论"},
        ]}
        actual = _review_agenda_closures(client, rows)
        self.assertEqual(actual, [("待办", {"text": "将公共设施年度报告相关建议提交分工小组讨论", "segments": [0, 45]})])

    def test_adjacent_decisions_merge_preserves_original_constraints(self):
        from meeting_rag.minutes import _consolidate_adjacent_decisions
        rows = [{"text": "上线前内部试用不得超过三次"}, {"text": "推广不能只依赖内部试用"}, {"text": "财务预算通过"}]
        decisions = [{"text": row["text"], "segments": [i]} for i, row in enumerate(rows)]
        client = Mock()
        client.complete_json.return_value = {"合并": [
            {"候选": [1, 2], "主题": "控制试用频率及推广渠道", "原话": "内部试用不得超过三次"},
            {"候选": [3, 99], "主题": "无效合并", "原话": "财务预算通过"},
        ]}
        actual = _consolidate_adjacent_decisions(client, rows, decisions)
        self.assertEqual(len(actual), 2)
        self.assertIn(rows[0]["text"], actual[0]["text"])
        self.assertIn(rows[1]["text"], actual[0]["text"])
        self.assertEqual(actual[0]["segments"], [0, 1])
        self.assertEqual(actual[1], decisions[2])

    def test_combined_constraints_require_two_source_quotes(self):
        from meeting_rag.minutes import _review_combined_constraints
        rows = [{"text": "内部推广次数需要适量，不能太多"},
                {"text": "不能完全依赖内部推广，要结合其他渠道"}]
        client = Mock()
        client.complete_json.return_value = {"决定": [
            {"内容": "控制内部推广频率，不能完全依赖内部推广", "依据": [1, 2],
             "限制原话": "需要适量，不能太多", "方式原话": "不能完全依赖内部推广"},
            {"内容": "每周限两次", "依据": [1, 2],
             "限制原话": "每周限两次", "方式原话": "不能完全依赖内部推广"},
        ]}
        self.assertEqual(_review_combined_constraints(client, rows, []),
                         [("决定", {"text": "控制内部推广频率，不能完全依赖内部推广", "segments": [0, 1]})])

    def test_closing_commitment_recheck_preserves_specific_objective(self):
        from meeting_rag.minutes import _review_closing_commitments
        rows = [{"text": "讨论背景"} for _ in range(28)]
        rows[20]["text"] = "本季度的服务质量至少维持上季度水平"
        rows[25]["text"] = "今天会议到此"
        client = Mock()
        client.complete_json.return_value = {"决定": [
            {"内容": "本季度服务质量至少维持上季度水平", "依据": [21], "原话": "至少维持上季度水平"}
        ], "待办": [{"内容": "周五交付", "依据": [21], "原话": "周五交付"}]}
        self.assertEqual(_review_closing_commitments(client, rows, {"决定": [], "待办": []}),
                         [("决定", {"text": "本季度服务质量至少维持上季度水平", "segments": [20]})])

    def test_resolution_gap_requires_verbatim_support(self):
        from meeting_rag.minutes import _review_resolution_gaps
        client = Mock()
        rows = [{"text": "讨论议程"} for _ in range(12)]
        rows[4]["text"] = "正式决定控制活动频率"
        client.complete_json.return_value = {"决定": [
            {"内容": "控制活动频率", "依据": [5], "原话": "控制活动频率"},
            {"内容": "预算增加", "依据": [5], "原话": "预算增加"},
        ], "待办": []}
        result = _review_resolution_gaps(client, rows, {"决定": [], "待办": []})
        self.assertEqual(result, [("决定", {"text": "控制活动频率", "segments": [4]})])

    def test_empty_but_valid_batch_is_not_retried(self):
        client = Mock()
        client.complete_json.return_value = {"要点": [], "决定": [], "待办": []}
        self.assertEqual(_extract_batch(client, [(1, "谢谢大家")]), ([], False))
        client.complete_json.assert_called_once()

    def test_short_audio_still_receives_an_independent_resolution_review(self):
        client = Mock()
        client.complete_json.side_effect = [
            {"要点": [{"内容": "讨论发布安排", "依据": [1]}], "决定": [], "待办": []},
            {"要点": [], "决定": [], "待办": [{"内容": "业务组提交材料", "依据": [2]}]},
            {"核对": []},
        ]
        rows = [{"text": "讨论发布安排", "start": 0, "end": 2},
                {"text": "请业务组提交材料", "start": 2, "end": 4}]
        notes = generate(client, rows)
        self.assertEqual(notes["待办"], [{"text": "业务组提交材料", "segments": [1]}])
        self.assertEqual(client.complete_json.call_count, 3)

    def test_uncovered_action_requires_evidence_in_gap(self):
        from meeting_rag.minutes import _review_action_gaps
        rows = [{"text": "会议讨论"} for _ in range(16)]
        rows[5]["text"] = "请各小组整理交付材料"
        rows[13]["text"] = "各组会后确认安排"
        client = Mock()
        def reply(_, payload):
            import json
            data = json.loads(payload)
            self.assertEqual(data["待核查编号"], [6])
            return {"要点": [], "决定": [], "待办": [
                {"内容": "各小组整理交付材料", "依据": [6]},
                {"内容": "无依据的候选", "依据": [3]},
            ]}
        client.complete_json.side_effect = reply
        self.assertEqual(_review_action_gaps(client, rows, [{"text": "各组确认安排", "segments": [13]}]),
                         [{"text": "各小组整理交付材料", "segments": [5]}])

    def test_dedupe_actions_removes_redundant_same_and_combined_owners(self):
        from meeting_rag.minutes import _dedupe_actions

        items = [
            {"text": "生产部后期安全措施奖罚问题，拟定合同及文件发送给主持人", "segments": [321, 322]},
            {"text": "生产部拟定安全措施奖罚问题的合同及文件，发送给主管。", "segments": [321, 322]},
            {"text": "市场部、设计部分别拟定后期安排文档发送给主持人", "segments": [323, 324]},
            {"text": "市场部拟定后期安排文档，发送给主管。", "segments": [323, 324]},
            {"text": "设计部拟定后期安排文档，发送给主管。", "segments": [323, 324]},
            {"text": "各部门散会后把相关材料交给主管。", "segments": [325, 326]},
        ]
        result = _dedupe_actions(items)
        texts = [row["text"] for row in result]
        self.assertEqual(len(texts), 3)
        self.assertEqual(sum(t.startswith("生产部") for t in texts), 1)
        self.assertEqual(sum(t.startswith("市场部拟定") for t in texts), 1)
        self.assertEqual(sum(t.startswith("设计部拟定") for t in texts), 1)

    def test_itemized_summary_requires_every_owner_and_shared_recipient(self):
        from meeting_rag.minutes import _dedupe_actions

        summary = {"text": "生产部、市场部、设计部分别拟定后期安排文档并发送给主持人：生产部拟定安全措施奖罚问题的合同及文件；市场部拟定后期安排文档；设计部拟定后期安排文档", "segments": [321, 322, 323, 324, 325]}
        items = [
            {"text": "生产部拟定安全措施奖罚问题的合同及文件，发送给主管。", "segments": [321, 322]},
            {"text": "市场部拟定后期安排文档，发送给主管。", "segments": [323, 324]},
            {"text": "设计部拟定后期安排文档，发送给主管。", "segments": [323, 324]},
        ]
        self.assertNotIn(summary, _dedupe_actions([summary, *items]))
        self.assertIn(summary, _dedupe_actions([summary, *items[:2]]))
        items[2] = dict(items[2], text="设计部拟定后期安排文档。")
        self.assertIn(summary, _dedupe_actions([summary, *items]))

    def test_detail_review_preserves_existing_action_and_requires_literal_missing_source(self):
        from meeting_rag.minutes import _complete_action_details

        rows = [{"text": "业务组联系供应商"}, {"text": "也要联系当地经销商"}, {"text": "下周反馈订单情况"}]
        actions = [{"text": "业务组联系供应商，下周反馈订单情况。", "segments": [0, 2]}]
        client = Mock()
        client.complete_json.return_value = {"补充": [{"编号": 1, "内容": "联系当地经销商", "原话": "当地经销商", "依据": [2]}]}
        self.assertEqual(_complete_action_details(client, rows, actions), [
            {"text": "业务组联系供应商，下周反馈订单情况；联系当地经销商。", "segments": [0, 1, 2]}])
        client.complete_json.return_value = {"补充": [{"编号": 1, "内容": "联系海外经销商", "原话": "海外经销商", "依据": [2]}]}
        self.assertEqual(_complete_action_details(client, rows, actions), actions)
        client.complete_json.return_value = {"补充": [{"编号": 1, "内容": "联系当地经销商", "原话": "当地经销商", "依据": [3]}]}
        self.assertEqual(_complete_action_details(client, rows, actions), actions)
        rows[1]["text"] = "技术部负责联系当地经销商"
        client.complete_json.return_value = {"补充": [{"编号": 1, "内容": "技术部联系当地经销商", "原话": "当地经销商", "依据": [2]}]}
        self.assertEqual(_complete_action_details(client, rows, actions), actions)

    def test_detail_review_adds_missing_literal_citation_for_existing_detail(self):
        from meeting_rag.minutes import _complete_action_details

        rows = [{"text": "业务组联系供应商"}, {"text": "也要联系当地经销商"}, {"text": "下周反馈订单情况"}]
        actions = [{"text": "业务组联系供应商和当地经销商，下周反馈订单情况。", "segments": [0, 2]}]
        client = Mock()
        client.complete_json.return_value = {"补充": []}
        self.assertEqual(_complete_action_details(client, rows, actions), [dict(actions[0], segments=[0, 1, 2])])

    def test_similar_assignments_with_distinct_department_names_are_retained(self):
        rows = [{"text": "市场部和设计部分别提交后期安排文档。", "start": 0, "end": 6}]
        client = Mock()
        client.complete_json.side_effect = [
            {"要点": [], "决定": [], "待办": [{"内容": "市场部拟定后期安排文档并发送给主管。", "依据": [1]}]},
            {"要点": [], "决定": [], "待办": [{"内容": "设计部拟定后期安排文档并发送给主管。", "依据": [1]}]},
            {"核对": [{"候选编号": [1, 2], "类别": "待办", "内容": "市场部拟定后期安排文档并发送给主管。", "依据": [1]}]},
        ]
        notes = generate(client, rows)
        self.assertEqual(len(notes["待办"]), 2)
        self.assertTrue(any(item["text"].startswith("设计部") for item in notes["待办"]))

    def test_provider_content_alias_preserves_note_with_valid_reference(self):
        client = Mock()
        client.complete_json.return_value = {"要点": [], "决定": [], "待办": [
            {"content": "业务组下周提交报告", "依据": [18]}]}
        notes, partial = _extract_batch(client, [(18, "业务组下周提交报告")])
        self.assertFalse(partial)
        self.assertEqual(notes, [("待办", {"text": "业务组下周提交报告", "segments": [17]})])
        client.complete_json.assert_called_once()

    def test_resolution_verification_merges_only_reviewed_candidates(self):
        candidates = [("待办", {"text": "提交材料", "segments": [1]}),
                      ("待办", {"text": "业务组提交材料", "segments": [0, 1]}),
                      ("决定", {"text": "方案通过", "segments": [2]})]
        source = [(1, "业务组"), (2, "下周提交材料"), (3, "方案通过")]
        client = Mock()
        client.complete_json.return_value = {"核对": [
            {"候选编号": [1, 2], "类别": "待办", "内容": "业务组下周提交材料", "依据": [1, 2]},
            {"候选编号": [3], "类别": "要点", "内容": "改写", "依据": [1]}]}
        self.assertEqual(_verify_resolution_group(client, candidates, source), [
            ("待办", {"text": "业务组下周提交材料", "segments": [0, 1]}), candidates[2]])

    def test_resolution_verification_cannot_absorb_an_action_into_a_decision(self):
        candidates = [("决定", {"text": "方案通过", "segments": [0]}),
                      ("待办", {"text": "业务组实施方案", "segments": [0, 1]})]
        client = Mock()
        client.complete_json.return_value = {"核对": [
            {"候选编号": [1, 2], "类别": "决定", "内容": "方案通过", "依据": [1, 2]}]}
        self.assertEqual(_verify_resolution_group(client, candidates, [(1, "方案通过"), (2, "业务组实施")]),
                         candidates)

    def test_verification_adds_literal_source_for_a_newly_explicit_object(self):
        candidates = [("待办", {"text": "业务组继续办理本案", "segments": [1]})]
        source = [(1, "本案为城市公共交通设施改造与维护项目"), (2, "请业务组继续办理本案")]
        client = Mock()
        client.complete_json.return_value = {"核对": [
            {"候选编号": [1], "类别": "待办", "内容": "业务组继续办理城市公共交通设施改造与维护项目", "依据": [2]}]}
        self.assertEqual(_verify_resolution_group(client, candidates, source), [
            ("待办", {"text": "业务组继续办理城市公共交通设施改造与维护项目", "segments": [0, 1]})])

    def test_resolution_review_receives_every_segment_in_order(self):
        import json

        segments = [{"text": f"讨论细节{i}，下一项安排"} for i in range(350)]
        segments[195]["text"] = "好，那就这样，下周五由业务组回报。"
        client = Mock()
        covered = set()

        def reply(_, payload):
            source = json.loads(payload)
            ids = [index for index, text in source]
            self.assertEqual(ids, list(range(ids[0], ids[-1] + 1)))
            covered.update(ids)
            return {"要点": [], "决定": [], "待办": ([{"内容": "业务组下周五回报", "依据": [196]}]
                    if 196 in ids else [])}

        client.complete_json.side_effect = reply
        notes = _review_resolutions(client, segments)
        self.assertEqual(covered, set(range(1, 351)))
        self.assertIn(("待办", {"text": "业务组下周五回报", "segments": [195]}), notes)

    def test_bad_batch_preserves_good_items_and_retries_only_missing_range(self):
        parts = [[(1, "版本发布通过")], [(2, "周五报告")], [(3, "下个月复盘")]]
        segments = [{"text": text} for [(idx, text)] in parts]
        fail = True
        calls = []

        def reply(_, payload):
            import json
            index = json.loads(payload)[0][0]
            calls.append(index)
            if index == 2 and fail:
                return {"要点": [{"内容": {}, "依据": [2]}], "待办": [{"内容": "待定", "依据": [99]}]}
            return {("决定" if index == 1 else "待办"): [{"内容": segments[index-1]["text"], "依据": [str(index)]}]}

        client = Mock()
        client.complete_json.side_effect = reply
        with patch("meeting_rag.minutes.batches", side_effect=lambda _: iter(parts)):
            coverage = {}
            notes = generate(client, segments, coverage=coverage)
            self.assertEqual(coverage, {"batches": 3, "incomplete": [[1, 1]]})
            self.assertEqual(sorted(calls), [1, 2, 2, 3])
            self.assertEqual(notes["决定"], [{"text": "版本发布通过", "segments": [0]}])
            self.assertEqual(notes["待办"], [{"text": "下个月复盘", "segments": [2]}])
            calls.clear()
            fail = False
            repaired = {}
            recovered = generate(client, segments, coverage=repaired, previous=(notes, coverage))
            self.assertEqual(calls, [2])
            self.assertEqual(repaired, {"batches": 3, "incomplete": []})
            self.assertEqual([row["segments"] for row in recovered["待办"]], [[1], [2]])

    def test_overview_uses_precise_audio_positions_and_requires_overview_intent(self):
        rows = [{"text": "通过版本发布", "start": 3, "end": 6},
                {"text": "周五提交报告", "start": 3600, "end": 3603}]
        notes = {"要点": [{"text": "通过版本发布，并须提交报告", "segments": [0, 1]}]}
        self.assertEqual(overview_section("总结会议的核心内容"), "要点")
        self.assertEqual(overview_section("会议有哪些待办？"), "待办")
        self.assertEqual(overview_section("有哪些待办事项和负责人？"), "待办")
        self.assertEqual(overview_section("会议中做出了哪些关键决策？"), "决定")
        self.assertIsNone(overview_section("市场部有哪些待办事项和负责人？"))
        self.assertIsNone(overview_section("会议中做出了哪些采购决策？"))
        for question in ("会议决定接下来干什么", "接下来有什么工作要做", "这场会议接下来要做哪些事情？",
                         "会后安排是什么", "下一步谁负责什么"):
            self.assertEqual(overview_section(question), "待办")
        self.assertEqual(overview_section("这次会议最后决定了什么？"), "决定")
        self.assertEqual(overview_section("本次会议主要讨论了什么"), "要点")
        self.assertIsNone(overview_section("会议决定采购六千吨远洋货轮了吗"))
        self.assertIsNone(overview_section("市场部接下来要做什么"))
        self.assertIsNone(overview_section("总结会议上小王关于预算的建议"))
        self.assertEqual(cross_overview_section("分别总结这两场会议的会后安排和待办事项。"), "待办")
        self.assertEqual(cross_overview_section("逐场总结所选三场会议的决定"), "决定")
        self.assertIsNone(cross_overview_section("两场会议市场部都有哪些待办事项？"))
        state = overview_answer("m", rows, notes, "要点", "task")
        self.assertEqual(state["status"], "answered")
        self.assertEqual([(row["start_time"], row["end_time"], row["audio_task_id"])
                          for row in state["retrieval_results"]], [(3, 6, "task"), (3600, 3603, "task")])

    def test_long_recording_repeated_words_trigger_audio_recheck(self):
        from types import SimpleNamespace
        from meeting_rag.audio_speakers import suspicious_transcript
        sample = SimpleNamespace(start=0, end=8, avg_logprob=-0.3, compression_ratio=1.1,
                                 text="本次会议确认下周五提交改选报告。")
        self.assertFalse(suspicious_transcript([sample]))
        sample.text = "育儿观念大调查里面看到" * 4
        self.assertTrue(suspicious_transcript([sample]))
        sample.text = "请不吝点赞订阅转发打赏支持"
        self.assertTrue(suspicious_transcript([sample]))

    def test_many_valid_references_do_not_discard_a_note(self):
        segments = [{"text": f"记录{i}"} for i in range(1, 16)]
        client = Mock()
        client.complete_json.return_value = {"决定": [{"内容": "会议确认记录", "依据": list(range(1, 16))}]}
        coverage = {}
        notes = generate(client, segments, coverage=coverage)
        self.assertEqual(notes["决定"][0]["segments"], list(range(15)))
        self.assertEqual(coverage["incomplete"], [])

    def test_overview_also_covers_the_end_of_the_meeting(self):
        rows = [{"text": f"项目{i}", "start": i * 60, "end": i * 60 + 1} for i in range(15)]
        notes = {"要点": [{"text": f"项目{i}", "segments": [i]} for i in range(7)],
                 "待办": [{"text": "末尾交办项目14", "segments": [14]}]}
        answer = overview_answer("meeting", rows, notes, "要点", "task")
        self.assertIn("末尾交办项目14", answer["answer"])
        self.assertTrue(any(source.get("start_time") == 14 * 60 for source in answer["retrieval_results"]))


class MinutesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.store = TaskStore(root / "jobs.db", root / "storage")
        self.client = Mock()
        self.client.complete_json.return_value = {"要点": [{"内容": "周五发布", "依据": [2]}]}

    def test_notes_keep_the_actual_source(self):
        tid = self.store.submit_file("meeting", "t.txt", b"Hello\nRelease Friday")
        run_worker(self.store, MaterialProcessor(self.store, minutes_client=self.client), once=True)
        api = TestClient(create_agent_app(None, None, processing_store=self.store))
        result = api.get(f"/api/process/tasks/{tid}/result").json()
        self.assertEqual(result["summary_kind"], "ai")
        self.assertEqual(result["summary_sources"], [{"segment_index": 1, "line_start": 2, "line_end": 2}])
        self.assertFalse(result["has_audio"])
        self.assertEqual(api.get(f"/api/process/tasks/{tid}/audio").status_code, 404)

    def test_regenerate_complete_minutes_preserves_previous_on_partial_failure(self):
        tid = self.store.submit_file("meeting", "t.txt", b"Hello\nRelease Friday")
        run_worker(self.store, MaterialProcessor(self.store, minutes_client=self.client), once=True)
        api = TestClient(create_agent_app(None, self.client, processing_store=self.store))
        base = f"/api/process/tasks/{tid}"
        original = api.get(base + "/result").json()
        self.client.complete_json.reset_mock()
        self.assertEqual(api.post(base + "/minutes").status_code, 200)
        self.client.complete_json.assert_not_called()
        self.client.complete_json.return_value = {"要点": [{"内容": "待发布", "依据": [2]},
                                                           {"内容": "缺失", "依据": [99]}]}
        self.assertEqual(api.post(base + "/minutes?regenerate=true").status_code, 503)
        self.assertEqual(api.get(base + "/result").json()["minutes"], original["minutes"])
        self.client.complete_json.return_value = {"要点": [{"内容": "确认周五发布", "依据": [2]}]}
        self.assertEqual(api.post(base + "/minutes?regenerate=true").status_code, 200)
        updated = api.get(base + "/result").json()
        self.assertEqual(updated["minutes"]["要点"][0]["text"], "确认周五发布")
        self.assertEqual(updated["segments"], original["segments"])

    def test_invalid_reference_or_unavailable_model(self):
        self.assertIsNone(summarize(self.client, [{"text": "one"}]))
        self.client.complete_json.side_effect = TimeoutError()
        tid = self.store.submit_file("meeting", "t.txt", b"original")
        run_worker(self.store, MaterialProcessor(self.store, minutes_client=self.client), once=True)
        api = TestClient(create_agent_app(None, None, processing_store=self.store))
        result = api.get(f"/api/process/tasks/{tid}/result").json()
        self.assertEqual(result["summary_kind"], "extract")
        self.assertIn("original", result["summary"])

    def test_local_highlights_include_late_actions_and_deduplicate(self):
        rows = [{"text": "报告进展"}] * 10 + [{"text": "请在周五提交报告"}]
        sections = local_highlights(rows, lambda texts: [[1., 0.], [0., 1.]])
        self.assertEqual(sections["要点"], [{"text": "报告进展", "segments": [0]}])
        self.assertEqual(sections["待办"], [{"text": "请在周五提交报告", "segments": [10]}])

    def test_retry_preserves_original_and_saves_notes(self):
        tid = self.store.submit_file("meeting", "t.txt", b"Hello\nRelease Friday")
        run_worker(self.store, MaterialProcessor(self.store), once=True)
        api = TestClient(create_agent_app(None, self.client, processing_store=self.store))
        base = f"/api/process/tasks/{tid}"
        self.client.complete_json.side_effect = TimeoutError()
        self.assertEqual(api.post(base+"/minutes").status_code, 503)
        self.assertEqual(api.get(base+"/result").json()["summary_kind"], "extract")
        self.client.complete_json.side_effect = None
        self.assertEqual(api.post(base+"/minutes").status_code, 200)
        data = api.get(base+"/result").json()
        self.assertEqual(data["summary_kind"], "ai")
        self.assertEqual(data["transcript"], "Hello\nRelease Friday")

    def test_media_requires_task_access(self):
        tid = self.store.submit_file("meeting", "a.wav", b"fake audio")
        self.store.claim("worker")
        self.store.finish(tid, {"index_status": "pending"}, "worker")
        api = TestClient(create_agent_app(None, None, processing_store=self.store,
                                         access_tokens={"full": None, "limited": ["meeting"]}))
        url = f"/api/process/tasks/{tid}/audio"
        self.assertEqual(api.get(url).status_code, 401)
        self.assertEqual(api.get(url, headers={"Authorization": "Bearer limited"}).status_code, 403)
        res = api.get(url, headers={"Authorization": "Bearer full", "Range": "bytes=0-3"})
        self.assertEqual(res.status_code, 206)
        self.assertEqual(res.content, b"fake")

    def test_shared_segments_with_distinct_action_constraints(self):
        from meeting_rag.minutes import _dedupe_actions

        for pair in (("周一", "周五"), ("100万元", "200万元"), ("无需", "需要"), ("甲方", "乙方"),
                     ("112年6月底", "113年6月底"), ("6月底", "7月底"),
                     ("保留3年，6月", "保留，6月"), ("2025年和2026年6月", "6月")):
            with self.subTest(pair=pair):
                rows = [{"text": f"市场部{term}提交项目验收报告", "segments": [1]} for term in pair]
                self.assertCountEqual(_dedupe_actions(rows), rows)
        # Same month/day where only the fuller wording includes the year should merge safely.
        merged_year = _dedupe_actions([
            {"text": "法务局于112年6月底下次市政大会报告国家赔偿事件处理委员会改选结果", "segments": [52, 53, 55, 56]},
            {"text": "法务局于6月底下次市政大会报告国家赔偿事件处理委员会改选结果", "segments": [13, 52, 53, 55, 56]},
        ])
        self.assertEqual(len(merged_year), 1)
        self.assertIn("112年6月底", merged_year[0]["text"])
        self.assertEqual(merged_year[0]["segments"], [13, 52, 53, 55, 56])

    def test_uncertain_proposal_is_not_a_decision(self):
        from meeting_rag.minutes import _final_resolution_categories

        row = {"text": "委员会正在转型中，建议比较有可能调整", "segments": [3]}
        sections = {"要点": [], "决定": [row], "待办": []}
        _final_resolution_categories(sections)
        self.assertEqual(sections, {"要点": [row], "决定": [], "待办": []})

    def test_owner_parsing_dedupe_and_category_cleanup(self):
        from meeting_rag.minutes import _dedupe_actions, _final_resolution_categories, _leading_owners

        self.assertEqual(_leading_owners("马上组织一次大培训，提升下属员工安全意识"), [])
        self.assertEqual(_leading_owners("国家赔偿事件处理委员会于6月底改选后进行报告"), ["国家赔偿事件处理委员会"])
        self.assertEqual(_leading_owners("下次会议请法务局报告国家赔偿事件处理委员会改选结果是否符合性别比例"), ["法务局"])
        # Collective wrap-up phrases stay unowned so the generic wrap-up rule keeps working.
        self.assertEqual(_leading_owners("散会后各部门整理相关材料并开展员工培训"), [])

        deduped = _dedupe_actions([
            {"text": "各相关部门立即组织普通安全培训，提升下边员工安全意识", "segments": [71, 72, 73, 74]},
            {"text": "马上组织一次大培训，提升下属员工安全意识", "segments": [71, 73, 74]},
            {"text": "各部门开展全员安全培训，提升员工安全意识。", "segments": [72, 74]},
            {"text": "市场部拟定后期安排文档，发送给主持人。", "segments": [324, 325]},
            {"text": "设计部拟定后期安排文档，发送给主持人。", "segments": [324, 325]},
            {"text": "法务局禁止向第三方披露客户名单。", "segments": [10, 11]},
            {"text": "法务局向第三方披露客户名单。", "segments": [10, 11]},
        ])
        texts = [item["text"] for item in deduped]
        self.assertEqual(len([t for t in texts if "安全培训" in t or "大培训" in t]), 1)
        self.assertIn("市场部拟定后期安排文档，发送给主持人。", texts)
        self.assertIn("设计部拟定后期安排文档，发送给主持人。", texts)
        self.assertEqual(len([t for t in texts if "披露客户名单" in t]), 2)

        sections = {
            "要点": [],
            "决定": [
                {"text": "市场部需实地考察客户需求并挖掘合作机会。", "segments": [290, 291]},
                {"text": "马上搞一次大培训，提升下属员工安全意识", "segments": [71, 73, 74]},
                {"text": "安全问责制度：出问题追究到人，一追到底", "segments": [256, 258, 260]},
                {"text": "正式决定预算上限调整为128万元。", "segments": [5, 6]},
            ],
            "待办": [
                {"text": "马上组织一次大培训，提升下属员工安全意识", "segments": [71, 73, 74]},
            ],
        }
        _final_resolution_categories(sections)
        d_texts = [item["text"] for item in sections["决定"]]
        a_texts = [item["text"] for item in sections["待办"]]
        self.assertEqual(d_texts, [
            "安全问责制度：出问题追究到人，一追到底",
            "正式决定预算上限调整为128万元。",
        ])
        self.assertIn("市场部需实地考察客户需求并挖掘合作机会。", a_texts)
        self.assertEqual(a_texts.count("马上组织一次大培训，提升下属员工安全意识"), 1)
        self.assertNotIn("马上搞一次大培训，提升下属员工安全意识", a_texts)

    def test_mixed_suggestion_constraint_split_and_grounding_checks(self):
        from meeting_rag.minutes import _final_resolution_categories, _validate_minutes_grounding

        sections = {
            "要点": [],
            "决定": [
                {"text": "秀场活动可聘请营销网红和媒体进行直播带货，但活动数量需少量，不能过多。", "segments": [0, 1]},
                {"text": "我认为应该先清库存再推进下半年方案。", "segments": [2]},
            ],
            "待办": [
                {"text": "坚持三不放过原则：责任人没有得到教训不能放过。", "segments": [3]},
                {"text": "在会后反复强调三不放过原则。", "segments": [3]},
            ],
        }
        _final_resolution_categories(sections)
        self.assertEqual([r["text"] for r in sections["决定"]], [
            "活动数量需少量，不能过多。",
            "坚持三不放过原则：责任人没有得到教训不能放过。",
        ])
        self.assertEqual(len(sections["要点"]), 2)
        self.assertEqual([r["text"] for r in sections["待办"]], ["在会后反复强调三不放过原则。"])

        # Fine-grained grounding checks: strip past praise, catch hallucinated co-owner & ungrounded date,
        # keep single-owner tasks and split boundary owner names ("市场|部").
        transcript = [
            {"text": "后期需要市场部和设计部把文档发给我，同时这边的话，市场"},
            {"text": "部也是需要尽快推进调研，把后期安排文档发送给主持人。"},
            {"text": "需要市场部把合作谈下来，然后你和设计部一起挑选样衣。"},
            {"text": "机器维护维修人员非常精心尽责我们也给予奖励，不合格不能入库。"},
            {"text": "公共债务管理委员会督导长官异动后需调整委员性别比例。"},
        ]
        check_secs = {
            "要点": [],
            "决定": [],
            "待办": [
                {"text": "市场部拟定后期安排文档，发送给主持人。", "segments": [1]},
                {"text": "市场部与生产部共同洽谈合作，并一起挑选样衣。", "segments": [2]},
                {"text": "生产部完成新款交付；维修人员非常精心尽责给予奖励；严格执行出入库检验。", "segments": [3]},
                {"text": "公共债务管理委员会调整委员性别比例，目标至113年5月13日。", "segments": [4]},
            ],
        }
        warnings = _validate_minutes_grounding(check_secs, transcript)
        kinds = [w["kind"] for w in warnings]
        self.assertIn("missing_co_owner_evidence", kinds)
        self.assertIn("stripped_past_progress_clause", kinds)
        self.assertIn("ungrounded_number", kinds)
        kept_texts = [r["text"] for r in check_secs["待办"]]
        self.assertIn("市场部拟定后期安排文档，发送给主持人。", kept_texts)
        self.assertIn("生产部完成新款交付；严格执行出入库检验。", kept_texts)
        self.assertNotIn("市场部与生产部共同洽谈合作，并一起挑选样衣。", kept_texts)
        self.assertNotIn("公共债务管理委员会调整委员性别比例，目标至113年5月13日。", kept_texts)

    def test_grounding_numbers_and_atomic_assignments(self):
        from meeting_rag.minutes import _validate_minutes_grounding
        transcript = [{"text": t} for t in [
            "预算120万元，减少3.5%。", "市场部提交清单", "设计部完成样衣",
            "法务局提交书面报告", "在112", "年6月30日改选",
        ]]
        sections = {"待办": [
            {"text": t, "segments": [0]} for t in
            ["预算20万元", "预算减少5%", "预算减少35%", "预算120万元，减少3.5%"]
        ] + [
            {"text": "市场部提交清单；设计部完成样衣", "segments": [1, 2]},
            {"text": "法务局提交书面报告，目标至12月", "segments": [3]},
            {"text": "112年6月30日改选", "segments": [4, 5]},
        ]}
        _validate_minutes_grounding(sections, transcript)
        self.assertEqual([x["text"] for x in sections["待办"]], [
            "预算120万元，减少3.5%", "市场部提交清单", "设计部完成样衣",
            "法务局提交书面报告。", "112年6月30日改选"])
        self.assertEqual(sections["待办"][2]["segments"], [2])
        self.assertFalse(sections.get("要点"))

    def test_unresolved_questions_and_contrast(self):
        from meeting_rag.minutes import _final_resolution_categories, _validate_minutes_grounding
        sections = {"决定": [
            {"text": "可以采用直播，但是仍需研究。", "segments": [0]},
            {"text": "可以采用直播，但是活动数量需少量。", "segments": [1]},
            {"text": "由主管部门持续办理", "segments": [2]},
        ], "待办": [], "要点": []}
        _final_resolution_categories(sections)
        _validate_minutes_grounding(sections, [{"text": t} for t in [
            "仍需研究", "活动数量需少量", "是不是就让主管部门持续办理"]])
        self.assertEqual([r["text"] for r in sections["决定"]], ["活动数量需少量。"])

    def test_report_month_does_not_inherit_election_year(self):
        from meeting_rag.minutes import _validate_minutes_grounding
        rows = {"待办": [{"text": "法务局于112年6月底报告改选结果", "segments": [0]},
                       {"text": "法务局于112年6月底报告改选结果", "segments": [2]}]}
        _validate_minutes_grounding(rows, [{"text": "请法务局在6月底进行报告"},
                                           {"text": "112年6月30日以后改选"},
                                           {"text": "法务局于113年6月底报告改选结果"}])
        self.assertEqual(rows["待办"], [{"text": "法务局于6月底报告改选结果", "segments": [0]}])

    def test_summary_does_not_turn_personal_suggestions_into_mandates(self):
        from meeting_rag.minutes import _validate_minutes_grounding
        rows = {"决定": [
            {"text": "活动需聘请嘉宾，但是人数不能太多。", "segments": [0, 1]},
            {"text": "开展市场调查；使用官方微博投票。", "segments": [2, 3]},
        ], "待办": [{"text": "开展市场调查（微博投票），收集客户意见。", "segments": [2, 3]}]}
        _validate_minutes_grounding(rows, [{"text": x} for x in [
            "我建议可以聘请嘉宾", "但是人数不能太多",
            "开展市场调查，收集客户意见", "我个人的建议是您可以在微博上发起投票"]])
        self.assertEqual([x["text"] for x in rows["决定"]], ["人数不能太多。"])
        self.assertEqual(rows["待办"][0]["text"], "开展市场调查，收集客户意见。")
        self.assertEqual(len(rows["要点"]), 2)

    def test_question_is_not_an_assignment_and_repeated_report_keeps_date(self):
        from meeting_rag.minutes import _validate_minutes_grounding
        rows = {"待办": [
            {"text": "业务部持续办理", "segments": [0]},
            {"text": "财务部于6月底下次例会报告预算", "segments": [1]},
            {"text": "下次例会请财务部报告预算。", "segments": [1]},
            {"text": "下次例会请财务部报告决算。", "segments": [1]},
            {"text": "行政部于8月底下次大会报告海州市政府安全管理委员会改选结果", "segments": [2]},
            {"text": "下次大会请行政部报告安全管理委员会改选结果。", "segments": [2]},
        ]}
        _validate_minutes_grounding(rows, [{"text": "是不是就让业务部持续办理"},
                                           {"text": "6月底下次例会请财务部报告预算、决算"},
                                           {"text": "8月底下次大会请行政部报告海州市政府安全管理委员会改选结果"}])
        self.assertEqual([x["text"] for x in rows["待办"]],
                         ["财务部于6月底下次例会报告预算", "下次例会请财务部报告决算。",
                          "行政部于8月底下次大会报告海州市政府安全管理委员会改选结果"])

    def test_standing_rule_decision_kept_and_unowned_duplicate_action_dropped(self):
        from meeting_rag.minutes import _final_resolution_categories

        sections = {
            "要点": [],
            "决定": [
                {"text": "对质量投诉必须追根溯源，从根源解决问题", "segments": [10, 11]},
                {"text": "库房通道禁止堆放杂物，发现杂物须及时清理，通道必须保持畅通无阻。", "segments": [20, 21, 22]},
                {"text": "法务局禁止对外提供客户名单。", "segments": [30, 31]},
            ],
            "待办": [
                {"text": "对质量投诉追根溯源，从根源解决问题", "segments": [10, 11]},
                {"text": "保持通道畅通无阻，及时清理通道上的杂物", "segments": [20, 21, 22]},
                {"text": "各单位周五提交通道整改报告", "segments": [20, 21, 22]},
                {"text": "法务局对外提供客户名单。", "segments": [30, 31]},
            ],
        }
        _final_resolution_categories(sections)
        self.assertEqual(len(sections["决定"]), 3)
        self.assertEqual([x["text"] for x in sections["待办"]], [
            "各单位周五提交通道整改报告",
            "法务局对外提供客户名单。",
        ])

    def test_generic_synonym_dedupe_and_distinct_clause_preservation(self):
        from meeting_rag.minutes import _dedupe_actions

        deduped = _dedupe_actions([
            {"text": "各部门对下属员工进行安全培训，马上搞大培训提升安全意识", "segments": [1, 2, 3, 4]},
            {"text": "各相关部门立即组织普通安全培训，提升下边员工安全意识", "segments": [1, 2, 3, 4]},
            {"text": "研发部门拟定季度计划文档，提交给主管。", "segments": [8, 9]},
            {"text": "运营部门拟定季度计划文档，提交给主管。", "segments": [8, 9]},
            {"text": "市场部实地考察客户需求并挖掘批量定制合作。", "segments": [12, 13, 14]},
            {"text": "市场部实地考察客户需求，挖掘合作机会并推广现有资源。", "segments": [13, 14, 15]},
        ])
        texts = [r["text"] for r in deduped]
        self.assertEqual(len([t for t in texts if "安全培训" in t]), 1)
        self.assertEqual(len([t for t in texts if "季度计划文档" in t]), 2)
        self.assertTrue(any("推广现有资源" in t for t in texts))

    def test_intra_clause_dedupe_role_owner_stripping_and_generic_multi_clause(self):
        from meeting_rag.minutes import _validate_minutes_grounding

        transcript = [
            {"text": "下属员工对待客户要积极主动，有疑问及时回答。"},
            {"text": "商品标签不要贴错，避免顾客结账时出现价格纠纷。"},
            {"text": "常规过渡内容，无角色提及。"},
            {"text": "通道里遗留的小推车，请区域负责人及时送回规划区。"},
            {"text": "请市场部与综艺节目洽谈合作，并挑选样品。"},
            {"text": "每个部门每天都要陈列特价商品，负责区域摆放到位。"},
        ]
        sections = {
            "要点": [],
            "决定": [],
            "待办": [
                {"text": "下属员工对待客户要积极主动，有疑问及时回答；各区域负责人确保商品标签准确无误，避免结账出现价格纠纷。", "segments": [0, 1]},
                {"text": "各区域负责人及时将遗留小推车送回规划区。", "segments": [3]},
                {"text": "市场部具体谈综艺节目合作，并共同挑选样品；市场部把综艺节目合作谈下来。", "segments": [4]},
                {"text": "各区域将折扣商品摆放到门口；每个部门每天都有特价商品并负责区域摆放。", "segments": [5]},
            ],
        }
        warnings = _validate_minutes_grounding(sections, transcript)
        kinds = [w["kind"] for w in warnings]
        self.assertIn("ungrounded_role_owner", kinds)
        self.assertIn("intra_clause_deduped", kinds)
        texts = [r["text"] for r in sections["待办"]]
        self.assertIn("确保商品标签准确无误，避免结账出现价格纠纷。", texts)
        self.assertIn("各区域负责人及时将遗留小推车送回规划区。", texts)
        self.assertIn("市场部具体谈综艺节目合作，并共同挑选样品。", texts)
        self.assertTrue(any("各区域将折扣商品摆放到门口；每个部门" in t for t in texts))
        # Ungrounded fabricated role must never be copied into 要点.
        self.assertFalse(sections["要点"])

    def test_numeric_direction_conflict_handling(self):
        from meeting_rag.minutes import _validate_minutes_grounding

        transcript = [
            {"text": "促销不以单纯降价为主，可以做200增多少或500增多少活动，核心是品牌展示。"},
            {"text": "本季度预算增加20.5万元，增长3.5%。"},
        ]
        sections = {
            "要点": [],
            "决定": [
                {"text": "促销不以单纯降价为主，可设满减活动（如200减多少、500减多少），核心是品牌展示。", "segments": [0]},
                {"text": "促销不以单纯降价为主，可设置如满200减多少、满500减多少等促销方式。", "segments": [0]},
                {"text": "本季度预算减少20.5万元。", "segments": [1]},
                {"text": "本季度预算增加20.5万元，增长3.5%。", "segments": [1]},
            ],
            "待办": [],
        }
        warnings = _validate_minutes_grounding(sections, transcript)
        kinds = [w["kind"] for w in warnings]
        self.assertIn("numeric_direction_conflict_stripped", kinds)
        self.assertIn("numeric_direction_conflict", kinds)
        self.assertEqual([r["text"] for r in sections["决定"]], [
            "促销不以单纯降价为主，可设满减活动，核心是品牌展示。",
            "促销不以单纯降价为主。",
            "本季度预算增加20.5万元，增长3.5%。",
        ])
        self.assertFalse(sections["要点"])

    def test_bounded_neighbor_and_topic_recovery_respects_boundaries(self):
        from meeting_rag.minutes import _validate_minutes_grounding

        transcript = [
            {"text": "之前议题提到绿色能源补贴方案。"},
            {"text": "案由：第二议题切换。"},
            {"text": "常规汇报内容。"},
            {"text": "可以和科学展活动谈一下合作。"},
            {"text": "常规讨论过渡。"},
            {"text": "需要市场部去联系门店。"},
            {"text": "设计部配合穿搭还有秀场"},
            {"text": "的一个安排需要协作。"},
            {"text": "背景说明一"},
            {"text": "有关数位性别暴力议题"},
            {"text": "背景说明二"},
            {"text": "请各单位及早准备相关工作。"},
            {"text": "请生产部配合。"},
            {"text": "过渡说明。"},
            {"text": "只要是新款都会保质完成。"},
        ]
        sections = {
            "要点": [],
            "决定": [],
            "待办": [
                {"text": "设计部配合市场部进行秀场安排。", "segments": [6]},
                {"text": "市场部洽谈科学展活动合作。", "segments": [4]},
                {"text": "业务组继续跟进绿色能源补贴方案。", "segments": [4]},
                {"text": "各单位及早准备数位性别暴力相关工作。", "segments": [8, 11]},
                {"text": "生产部保质完成设计部新款。", "segments": [12]},
            ],
        }
        _validate_minutes_grounding(sections, transcript)
        by_prefix = {r["text"][:4]: r["segments"] for r in sections["待办"]}
        self.assertEqual(by_prefix["设计部配"], [5, 6, 7])
        self.assertIn(3, by_prefix["市场部洽"])
        # Must stop at "案由：第二议题切换。" and NOT pull segment 0.
        self.assertNotIn(0, by_prefix["业务组继"])
        self.assertIn(9, by_prefix["各单位及"])
        self.assertIn(14, by_prefix["生产部保"])

    def test_consequence_conditional_hedged_and_confirmed_proposal(self):
        from meeting_rag.minutes import _final_resolution_categories, _validate_minutes_grounding

        transcript = [
            {"text": "坚持责任制度后，才能杜绝事故再次发生。"},
            {"text": "我觉得这个方案是可以实行的。"},
            {"text": "如果需要在展厅这边可以做一个资料研发员的话，比较有价值。"},
            {"text": "在备注里面可能需要把它多做一些说明，或许大家比较理解。"},
            {"text": "我建议可以采用线上预约制度，大家讨论后一致同意表决通过。"},
            {"text": "客户维系要做好，不能只靠老客户；因此要求市场部挖掘新客户。"},
        ]
        sections = {
            "要点": [],
            "决定": [
                {"text": "坚持责任制度后，才能杜绝事故再次发生", "segments": [0]},
                {"text": "方案：改造现有库存清仓。", "segments": [1]},
                {"text": "会议一致同意采用线上预约制度。", "segments": [4]},
                {"text": "客户维系必须做好，不能仅靠老客户；因此要求市场部挖掘新客户", "segments": [5]},
            ],
            "待办": [
                {"text": "市场部考虑在调查时拍摄宣传视频，可买热度。", "segments": [0]},
                {"text": "设计部推出限定款，并考虑邀请嘉宾参与设计。", "segments": [0]},
                {"text": "在展厅进行资料研发工作。", "segments": [2]},
                {"text": "在备注中补充说明，以便更好理解。", "segments": [3]},
            ],
        }
        _final_resolution_categories(sections)
        _validate_minutes_grounding(sections, transcript)
        d_texts = [r["text"] for r in sections["决定"]]
        self.assertIn("会议一致同意采用线上预约制度。", d_texts)
        self.assertIn("客户维系必须做好，不能仅靠老客户。", d_texts)
        self.assertNotIn("坚持责任制度后，才能杜绝事故再次发生", d_texts)
        self.assertNotIn("方案：改造现有库存清仓。", d_texts)
        a_texts = [r["text"] for r in sections["待办"]]
        self.assertIn("市场部挖掘新客户", a_texts)
        self.assertIn("设计部推出限定款。", a_texts)
        self.assertFalse(any("考虑" in t for t in a_texts))
        self.assertFalse(any("展厅" in t for t in a_texts))
        self.assertFalse(any("备注" in t for t in a_texts))
        kp_texts = [r["text"] for r in sections["要点"]]
        self.assertTrue(any("邀请嘉宾" in t for t in kp_texts))
        self.assertTrue(any("拍摄宣传视频" in t for t in kp_texts))

    def test_compound_tasks_keep_different_owners_polarity_and_dates(self):
        from meeting_rag.minutes import _validate_minutes_grounding
        for second in ["设计部提交客户调查报告", "市场部不得提交客户调查报告", "市场部下周提交客户调查报告"]:
            first = "市场部提交客户调查报告"
            rows = {"待办": [{"text": first + "；" + second, "segments": [0, 1]}]}
            _validate_minutes_grounding(rows, [{"text": first}, {"text": second}])
            self.assertEqual("；".join(x["text"] for x in rows["待办"]), first + "；" + second)

    def test_optional_invitation_and_unverified_meeting(self):
        from meeting_rag.minutes import _final_resolution_categories, _validate_minutes_grounding
        rows = {"决定": [{"text": "活动可邀请嘉宾。", "segments": [0]},
                       {"text": "活动可邀请嘉宾；人数不能太多。", "segments": [0]},
                       {"text": "正式决定可邀请专家。", "segments": [1]}],
                "待办": [{"text": "在班前会、班后会反复强调安全要求", "segments": [2]},
                       {"text": "销售部负责洽谈活动合作，生产部与销售部共同挑选样品。", "segments": [3]}],
                "要点": []}
        _final_resolution_categories(rows)
        _validate_minutes_grounding(rows, [{"text": t} for t in [
            "活动可邀请嘉宾，人数不能太多", "正式决定可邀请专家", "反复强调安全要求",
            "销售部负责洽谈活动合作，你和销售部共同挑选样品"]])
        self.assertEqual([x["text"] for x in rows["决定"]], ["人数不能太多。", "正式决定可邀请专家。"])
        self.assertEqual([x["text"] for x in rows["待办"]], ["反复强调安全要求", "销售部负责洽谈活动合作。"])

    def test_report_aliases_and_optional_followup(self):
        from meeting_rag.minutes import _validate_minutes_grounding
        rows = {"待办": [
            {"text": "请财务部于5月底下次管理大会报告预算", "segments": [0, 1]},
            {"text": "下次委员大会请财务部报告预算", "segments": [0]},
            {"text": "销售部策划活动，并落实线上宣传推广。", "segments": [2]},
        ]}
        _validate_minutes_grounding(rows, [{"text": t} for t in [
            "下次请财务部报告预算", "5月底进行报告", "我建议可以线上宣传推广，但是销售部策划活动"]])
        self.assertEqual([x["text"] for x in rows["待办"]],
                         ["请财务部于5月底下次会议报告预算", "销售部策划活动。"])
