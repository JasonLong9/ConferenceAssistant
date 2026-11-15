import unittest
import io
import json
from unittest.mock import patch

from meeting_rag.real_agent import DeepSeekJSON, make_real_adapters, build_real_graph, _json_object, _evidence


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


if __name__ == "__main__":
    unittest.main()
