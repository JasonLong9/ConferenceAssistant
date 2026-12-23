import unittest
import io
import json
from unittest.mock import patch

from meeting_rag.real_agent import DeepSeekJSON, make_real_adapters, build_real_graph, _json_object, _evidence, _retrieval_queries


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def complete_json(self, system, user):
        self.calls.append((system, user))
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


class RealAdapterTests(unittest.TestCase):
    def test_independent_cross_meeting_subquestion_keeps_its_own_subject(self):
        from meeting_rag.agent_api import locate_text_source
        question = "教育部和行政院分别提出多少年？另外法律修订由哪个部门提出？"
        self.assertIn("另外法律修订由哪个部门提出", _retrieval_queries(question))
        self.assertEqual(locate_text_source([{"line_start": 3, "line_end": 3, "text": "正式批准"},
                                            {"line_start": 5, "line_end": 5, "text": "预算85万元"}],
                                           "批准\n预算85"), (3, 5))
        self.assertIsNone(locate_text_source([{"line_start": 1, "text": "重复"}, {"line_start": 2, "text": "重复"}], "重复"))
    def test_adaptive_cross_meeting_retrieval_balances_and_escalates(self):
        calls = []
        first = dict(self.docs()[0], meeting_name="会议一", content="会议一报告")
        second = dict(first, meeting_id="m2", meeting_name="会议二", chunk_id="c2", content="会议二计划")
        class Service:
            retrieval = "adaptive"
            reranker = object()

            def search(self, question, meeting_id, top_k, *, allowed_meeting_ids, mode):
                calls.append((meeting_id, allowed_meeting_ids, mode))
                result = first if meeting_id == "m1" else second
                return [dict(result, retrieval_method=mode)]

        client = FakeClient([{"sufficient": False, "retryable": True},
                             {"sufficient": True, "retryable": False},
                             {"answer": "报告和计划", "claims": [{"text": "报告和计划", "citations": ["c1", "c2"]}]},
                             {"supported": True}])
        scope = frozenset({"m1", "m2"})
        graph = build_real_graph(Service(), client, initial_top_k=2, max_retries=1,
                                 allowed_meeting_ids=scope, selected_meeting_ids=("m1", "m2"))
        result = graph.invoke({"question": "两场会议的内容是什么？", "meeting_id": None, "trace": [], "retry_count": 0})
        self.assertEqual(result["status"], "answered")
        self.assertEqual(calls, [("m1", scope, "hybrid"), ("m2", scope, "hybrid"),
                                 ("m1", scope, "rerank"), ("m2", scope, "rerank")])
        self.assertEqual(set(result["citations"]), {"c1", "c2"})
        self.assertIn("会议一", client.calls[-1][1])
        self.assertIn("会议二", client.calls[-1][1])

    def test_multi_question_retrieval_preserves_subject_and_concrete_scope(self):
        question = "市场部之后要开展什么调查、拓展哪些销售渠道？请引用原文。"
        self.assertEqual(_retrieval_queries(question), [question, "市场部之后要开展什么调查", "市场部拓展哪些销售渠道"])
        other = "市场部需要做什么、设计部如何配合？"
        self.assertEqual(_retrieval_queries(other), [other, "市场部需要做什么", "设计部如何配合"])
        self.assertEqual(_retrieval_queries("市场部有哪些调查、推广、销售任务？"), ["市场部有哪些调查、推广、销售任务？"])

    def test_real_graph_retrieves_both_subquestions_without_mixing_versions(self):
        first = dict(self.docs()[0], source_version="v1")
        survey = dict(first, chunk_id="survey", content="市场部发放调查问卷")
        channel = dict(first, chunk_id="channel", content="市场部拓展加盟门店")
        stale = dict(channel, chunk_id="stale", source_version="v2")
        calls = []

        class Service:
            def search(self, question, meeting_id, top_k, *, allowed_meeting_ids):
                calls.append((question, meeting_id, top_k, allowed_meeting_ids))
                if question == "市场部需要做什么调查":
                    return [survey, stale]
                if question == "市场部拓展哪些渠道":
                    return [channel]
                return [first]

        client = FakeClient([{"sufficient": True, "retryable": False},
                             {"answer": "调查和渠道", "claims": [{"text": "调查和渠道", "citations": ["survey", "channel"]}]},
                             {"supported": True}])
        graph = build_real_graph(Service(), client, initial_top_k=2, max_retries=0,
                                 allowed_meeting_ids=["m1"])
        result = graph.invoke({"question": "市场部需要做什么调查、拓展哪些渠道？", "meeting_id": "m1", "trace": [], "retry_count": 0})
        self.assertEqual(result["status"], "answered")
        self.assertEqual([doc["chunk_id"] for doc in result["retrieval_results"]], [first["chunk_id"], "survey", "channel"])
        self.assertEqual([call[0] for call in calls], ["市场部需要做什么调查、拓展哪些渠道？", "市场部需要做什么调查", "市场部拓展哪些渠道"])
        self.assertTrue(all(call[1] == "m1" and call[3] == ["m1"] for call in calls))

    def test_real_graph_locates_minutes_evidence_for_each_subquestion(self):
        first = self.docs()[0]
        channel = dict(first, chunk_id="channel", content="拓展加盟门店和大订单")
        calls = []

        class Service:
            def search(self, question, meeting_id, top_k):
                return [first]

        def context(question, meeting_id):
            calls.append(question)
            return [channel] if question == "市场部拓展哪些渠道" else [first]

        client = FakeClient([{"sufficient": True, "retryable": False},
                             {"answer": "加盟门店和大订单", "claims": [{"text": "加盟门店和大订单", "citations": ["channel"]}]},
                             {"supported": True}])
        graph = build_real_graph(Service(), client, initial_top_k=1, max_retries=0, context_retriever=context)
        result = graph.invoke({"question": "市场部需要做什么调查、拓展哪些渠道？", "meeting_id": "m1", "trace": [], "retry_count": 0})
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["citations"], ["channel"])
        self.assertIn("市场部拓展哪些渠道", calls)

    def test_partial_evidence_allows_only_supported_portion_to_be_generated(self):
        client = FakeClient([{"sufficient": False, "partial": True, "reason": "one part supported", "retryable": False}])
        check, _, _ = make_real_adapters(client)
        result = check("调查与渠道是什么", [{"chunk_id": "a", "content": "发放调查问卷"}])
        self.assertTrue(result["sufficient"])
        self.assertTrue(result["partial"])
    def test_zhipu_flash_does_not_reuse_other_cloud_keys(self):
        env = {"CONFERENCE_MODEL_MODE": "zhipu", "ZHIPU_API_KEY": "test-zhipu",
               "SILICONFLOW_API_KEY": "unused", "DEEPSEEK_API_KEY": "unused"}
        response = io.BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}')
        with patch.dict("os.environ", env, clear=True), patch("urllib.request.urlopen", return_value=response) as send:
            client = DeepSeekJSON()
            self.assertEqual(client.complete_json("test", "test"), {})
            request = send.call_args.args[0]
            self.assertEqual(request.full_url, "https://open.bigmodel.cn/api/paas/v4/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer test-zhipu")
            data = json.loads(request.data)
            self.assertEqual(data["model"], "glm-4.7-flash")
            self.assertEqual(data["thinking"], {"type": "disabled"})
            self.assertNotIn("enable_thinking", data)
            with self.assertRaises(ValueError):
                DeepSeekJSON(endpoint="https://unrelated.invalid")
        del env["ZHIPU_API_KEY"]
        with patch.dict("os.environ", env, clear=True), self.assertRaises(RuntimeError):
            DeepSeekJSON()

    def test_siliconflow_uses_exact_model_and_isolated_credentials(self):
        env = {"CONFERENCE_MODEL_MODE": "siliconflow", "DEEPSEEK_API_KEY": "unused",
               "CONFERENCE_MODEL_URL": "https://unrelated.invalid", "SILICONFLOW_API_KEY": "test-key"}
        response = io.BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}')
        with patch.dict("os.environ", env, clear=True), patch("urllib.request.urlopen", return_value=response) as send:
            client = DeepSeekJSON()
            self.assertEqual(client.complete_json("test", "test"), {})
            request = send.call_args.args[0]
            self.assertEqual(request.full_url, "https://api.siliconflow.cn/v1/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
            data = json.loads(request.data)
            self.assertEqual(data["model"], "Qwen/Qwen3.5-4B")
            self.assertFalse(data["enable_thinking"])
            self.assertEqual(data["response_format"]["type"], "json_object")
            with self.assertRaises(ValueError):
                DeepSeekJSON(endpoint="https://unrelated.invalid")
        del env["SILICONFLOW_API_KEY"]
        with patch.dict("os.environ", env, clear=True), self.assertRaises(RuntimeError):
            DeepSeekJSON()

    def test_xing_and_qwen_share_transport_but_select_different_models(self):
        from meeting_rag.real_agent import ChatClient

        environment = {"CONFERENCE_MODEL_MODE": "xing", "SILICONFLOW_API_KEY": "test-key"}
        response = io.BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}')
        with patch.dict("os.environ", environment, clear=True):
            xing = ChatClient()
            qwen = ChatClient(mode="siliconflow")
            self.assertEqual(xing.model, "XingChenAGI/Xing4.1-Preview")
            self.assertEqual(qwen.model, "Qwen/Qwen3.5-4B")
            self.assertEqual(xing.endpoint, qwen.endpoint)
            self.assertEqual(xing.api_key, qwen.api_key)
            with patch("urllib.request.urlopen", return_value=response) as send:
                self.assertEqual(xing.complete_json("test", "test"), {})
                payload = json.loads(send.call_args.args[0].data)
                self.assertEqual(payload["model"], xing.model)
                self.assertFalse(payload["enable_thinking"])

    def test_provider_usage_is_counted_without_storing_messages(self):
        from meeting_rag.real_agent import ChatClient
        environment = {"CONFERENCE_MODEL_MODE": "xing", "SILICONFLOW_API_KEY": "test-key"}
        response = io.BytesIO(b'{"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":100,"completion_tokens":12,"prompt_tokens_details":{"cached_tokens":40}}}')
        with patch.dict("os.environ", environment, clear=True):
            client = ChatClient()
            with patch("urllib.request.urlopen", return_value=response):
                client.complete_json("system", "question")
            usage = client.usage_snapshot()
        self.assertEqual(usage["requests"], 1)
        self.assertEqual(usage["reported_requests"], 1)
        self.assertEqual(usage["prompt_tokens"], 100)
        self.assertEqual(usage["completion_tokens"], 12)
        self.assertEqual(usage["cached_prompt_tokens"], 40)
        self.assertNotIn("messages", usage)

    def test_siliconflow_short_references_round_trip(self):
        client = FakeClient([{"answer": "答", "claims": [{"text": "答", "citations": ["S1"]}]},
                             {"answer": "答", "claims": [{"text": "答", "citations": ["S9"]}]},
                             {"answer": "答", "claims": [{"text": "答", "citations": ["S9"]}]}])
        client.mode = "siliconflow"
        _, generate, _ = make_real_adapters(client)
        docs = self.docs()
        self.assertEqual(generate("问", docs)["answer"], "答 [c1]")
        self.assertIn("chunk_id=S1", client.calls[0][1])
        self.assertEqual(docs[0]["chunk_id"], "c1")
        with self.assertRaises(ValueError):
            generate("问", docs)

    def test_generator_retries_once_on_malformed_output(self):
        client = FakeClient([
            {"answer": "bad", "claims": []},
            {"answer": "答", "claims": [{"text": "答", "citations": ["S1"]}]},
        ])
        client.mode = "siliconflow"
        _, generate, _ = make_real_adapters(client)
        self.assertEqual(generate("问", self.docs())["answer"], "答 [c1]")
        self.assertEqual(len(client.calls), 2)

    def docs(self):
        return [{"chunk_id": "c1", "meeting_id": "m1", "source_type": "transcript",
                 "speaker_id": "Speaker_1", "start_time": 0.0, "end_time": 11.0,
                 "content": "测试文本"}]

    def test_json_response_and_structured_generator(self):
        client = FakeClient([{
            "answer": "答案",
            "claims": [{"text": "答案", "citations": ["c1"]}],
        }])
        _, generator, _ = make_real_adapters(client)
        result = generator("问题", self.docs())
        self.assertIn("[c1]", result["answer"])
        self.assertEqual(result["claims"][0]["citations"], ["c1"])
        self.assertIn('"citations":["example_review"]', client.calls[0][0])

    def test_evidence_checker_accepts_explicit_scope_context(self):
        client = FakeClient([{"sufficient": True, "reason": "scope supplied", "retryable": False}])
        evidence, _, _ = make_real_adapters(client, scope_label="第二份纪要；meeting_id=meeting-154238")
        evidence("王忠英发言", self.docs())
        self.assertIn("第二份纪要", client.calls[0][1])
        self.assertIn("meeting-154238", client.calls[0][1])

    def test_generator_and_semantic_checker_receive_scope_context(self):
        client = FakeClient([
            {"answer": "回答", "claims": [{"text": "事实", "citations": ["c1"]}]},
            {"supported": True},
        ])
        _, generator, semantic = make_real_adapters(client, scope_label="第二份纪要；meeting_id=meeting-154238")
        generated = generator("问题", self.docs())
        semantic("问题", generated["claims"][0], self.docs()[0])
        self.assertIn("meeting-154238", client.calls[0][1])
        self.assertIn("第二份纪要", client.calls[0][1])
        self.assertIn("meeting-154238", client.calls[1][1])
        self.assertIn("第二份纪要", client.calls[1][1])

    def test_unknown_semantic_verdict_is_conservative(self):
        client = FakeClient([{"supported": "unknown"}])
        _, _, checker = make_real_adapters(client)
        self.assertIsNone(checker("问题", {"text": "主张"}, self.docs()[0]))
        self.assertIn("Speaker_1", client.calls[0][1])
        self.assertIn("11.0", client.calls[0][1])

    def test_retrieval_prefix_does_not_claim_full_document_coverage(self):
        docs = [dict(self.docs()[0], chunk_index=0), dict(self.docs()[0], chunk_index=None)]
        self.assertIn("do not establish that the full source was examined", _evidence(docs))

    def test_evidence_exposes_order_and_chunk_boundary_metadata(self):
        docs = [dict(self.docs()[0], chunk_index=1, source_version="v"),
                dict(self.docs()[0], chunk_id="c0", chunk_index=0, source_version="v")]
        text = _evidence(docs)
        self.assertLess(text.index("chunk_index=0"), text.index("chunk_index=1"))
        self.assertIn("source_version=v", text)
        self.assertIn("chunk_time_seconds=0.0..11.0", text)
        self.assertIn("only merge same source_version with adjacent chunk_index", text)

    def test_non_adjacent_chunks_are_marked_as_not_mergeable(self):
        docs = [dict(self.docs()[0], chunk_index=0, source_version="v"),
                dict(self.docs()[0], chunk_id="c2", chunk_index=2, source_version="v")]
        text = _evidence(docs)
        self.assertIn("only merge same source_version with adjacent chunk_index", text)
        self.assertIn("Do not infer that an event never occurred", text)

    def test_unlisted_answer_text_is_never_released(self):
        client = FakeClient([{"answer": "未经支持的完整姓名", "claims": [
            {"text": "文本仅含称谓", "citations": ["c1"]}]}])
        _, generate, _ = make_real_adapters(client)
        self.assertNotIn("完整姓名", generate("姓名", self.docs())["answer"])

    def test_empty_citations_and_string_booleans_rejected(self):
        client = FakeClient([{"answer": "答案", "claims": [{"text": "答案", "citations": []}]},
                             {"answer": "答案", "claims": [{"text": "答案", "citations": []}]},
                             {"sufficient": True, "retryable": "false"}])
        evidence, generate, _ = make_real_adapters(client)
        with self.assertRaises(ValueError):
            generate("问题", self.docs())
        with self.assertRaises(ValueError):
            evidence("问题", self.docs())

    def test_http_payload_parsing_and_timeout_are_explicit(self):
        client = DeepSeekJSON(api_key="unit-test-placeholder", timeout=7)
        response = io.BytesIO(json.dumps({"choices": [{"message": {"content": '{"supported": true}'}}]}).encode())
        with patch("urllib.request.urlopen", return_value=response) as transport:
            self.assertIs(client.complete_json("system", "evidence")["supported"], True)
            self.assertEqual(transport.call_args.kwargs["timeout"], 7)
        with patch("urllib.request.urlopen", side_effect=TimeoutError("sensitive text")):
            with self.assertRaisesRegex(RuntimeError, "TimeoutError") as error:
                client.complete_json("system", "evidence")
            self.assertNotIn("sensitive text", str(error.exception))

    def test_compiled_graph_rejects_cross_meeting_service_response(self):
        class Service:
            def search(self, *args):
                return [{"chunk_id": "wrong", "meeting_id": "other", "content": "text"}]
        client = FakeClient([])
        graph = build_real_graph(Service(), client, initial_top_k=1, max_retries=0)
        state = graph.invoke({"question": "问题", "meeting_id": "m1", "trace": [], "retry_count": 0})
        self.assertEqual(state["status"], "abstained")
        self.assertEqual(state["retrieval_results"], [])
        self.assertEqual(client.calls, [])

    def test_malformed_response_fails_closed(self):
        with self.assertRaises(ValueError):
            _json_object("[]")
        client = FakeClient([ValueError("timeout")])
        evidence, _, _ = make_real_adapters(client)
        with self.assertRaises(ValueError):
            evidence("问题", self.docs())

    def test_api_adapter_requires_explicit_key(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(RuntimeError):
                DeepSeekJSON(api_key="")

    def test_compiled_graph_wires_real_adapters_without_mock_workflow(self):
        class Service:
            def search(self, question, meeting_id, top_k):
                return self_docs

        self_docs = self.docs()
        client = FakeClient([
            {"sufficient": True, "reason": "supported", "retryable": True},
            {"answer": "答案", "claims": [{"text": "答案", "citations": ["c1"]}]},
            {"supported": True},
        ])
        try:
            from meeting_rag.agent import build_langgraph
            graph = build_real_graph(Service(), client, initial_top_k=1, max_retries=0)
        except RuntimeError as exc:
            self.skipTest(str(exc))
        result = graph.invoke({"question": "问题", "meeting_id": "m1", "retry_count": 0,
                               "max_retries": 0, "status": "running", "trace": []})
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["citations"], ["c1"])
        self.assertEqual(len(client.calls), 3)

    def test_real_graph_applies_boundary_expander_to_merged_sources(self):
        first = self.docs()[0]
        second = dict(first, chunk_id="c2", content="市场")
        third = dict(first, chunk_id="c3", content="部提交后期安排")

        class Service:
            def search(self, question, meeting_id, top_k):
                return [first]

        client = FakeClient([{"sufficient": True, "retryable": False},
                             {"answer": "市场部提交后期安排", "claims": [{"text": "市场部提交后期安排", "citations": ["c2", "c3"]}]},
                             {"supported": True}])
        graph = build_real_graph(Service(), client, initial_top_k=1, max_retries=0,
                                 context_retriever=lambda _q, _m: [second],
                                 boundary_expander=lambda docs, _m: docs + [third])
        result = graph.invoke({"question": "市场部交什么", "meeting_id": "m1", "trace": [], "retry_count": 0})
        self.assertEqual(result["status"], "answered")
        self.assertEqual([doc["chunk_id"] for doc in result["retrieval_results"]], ["c1", "c2", "c3"])
        self.assertEqual(result["citations"], ["c2", "c3"])

    def test_real_graph_includes_extra_original_passages_once(self):
        first = self.docs()[0]
        second = dict(first, chunk_id="c2", content="决定继续办理")

        class Service:
            def search(self, question, meeting_id, top_k):
                return [first]

        client = FakeClient([{"sufficient": True, "retryable": False},
                             {"answer": "继续办理", "claims": [{"text": "继续办理", "citations": ["c2"]}]},
                             {"supported": True}])
        graph = build_real_graph(Service(), client, initial_top_k=1, max_retries=0,
                                 context_retriever=lambda _question, _meeting: [first, second])
        result = graph.invoke({"question": "如何决定", "meeting_id": "m1", "trace": [], "retry_count": 0})
        self.assertEqual(result["status"], "answered")
        self.assertEqual([doc["chunk_id"] for doc in result["retrieval_results"]], ["c1", "c2"])
        self.assertEqual(result["citations"], ["c2"])


if __name__ == "__main__":
    unittest.main()
