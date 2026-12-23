import unittest

from meeting_rag.agent import QAWorkflow


DOCS = [
    {"chunk_id": "c1", "meeting_id": "m1", "meeting_name": "一号会议", "content": "硒元素有助于抗氧化。", "source_type": "minutes", "speaker_id": None, "start_time": None, "end_time": None},
    {"chunk_id": "c2", "meeting_id": "m1", "meeting_name": "一号会议", "content": "行动项是完善法规。", "source_type": "minutes", "speaker_id": None, "start_time": None, "end_time": None},
    {"chunk_id": "c3", "meeting_id": "m2", "meeting_name": "二号会议", "content": "Speaker_1：这是转录原文。", "source_type": "transcript", "speaker_id": "Speaker_1", "start_time": 0.0, "end_time": 11.0},
]


class AgentWorkflowTests(unittest.TestCase):
    def test_citation_repair_recovers_only_independently_verified_claim(self):
        def generate(question, docs):
            return {"answer": "完善法规 [c1]；这是转录原文 [c3]", "claims": [
                {"text": "完善法规", "citations": ["c1"]}, {"text": "这是转录原文", "citations": ["c3"]}]}
        def semantic(question, claim, doc):
            return claim["text"] in doc["content"]
        def repair(question, claims, docs):
            self.assertEqual([claim["text"] for claim in claims], ["完善法规"])
            return {0: ["c2"]}
        result = QAWorkflow(self.retriever, generate, self.checker, semantic_checker=semantic,
                            citation_repair=repair).run("两场会议有什么内容？")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["citations"], ["c2", "c3"])
        self.assertIn("完善法规 [c2]", result["answer"])
        self.assertNotIn("暂缺", result["answer"])

    def test_dropped_claim_on_full_evidence_retries_once_then_falls_back(self):
        calls = []
        def generate(question, docs):
            calls.append(len(docs))
            if len(calls) == 1:
                return {"answer": "a", "claims": [
                    {"text": "完善法规", "citations": ["c2"]},
                    {"text": "无据补充", "citations": ["c1"]},
                ]}
            return {"answer": "b", "claims": [
                {"text": "完善法规", "citations": ["c2"]},
                {"text": "仍无据", "citations": ["c1"]},
            ]}
        def semantic(question, claim, doc):
            return claim["text"] in doc["content"]
        result = QAWorkflow(self.retriever, generate, self.checker, semantic_checker=semantic,
                            initial_top_k=2, max_retries=1).run("两件事？")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["citations"], ["c2"])
        self.assertIn("其余内容暂缺少", result["answer"])
        self.assertEqual(len(calls), 2)

    def test_dropped_claim_retry_recovers_full_answer_when_second_pass_succeeds(self):
        calls = []
        def generate(question, docs):
            calls.append(len(docs))
            if len(calls) == 1:
                return {"answer": "a", "claims": [
                    {"text": "完善法规", "citations": ["c2"]},
                    {"text": "无据补充", "citations": ["c1"]},
                ]}
            return {"answer": "完善法规 [c2]\n这是转录原文 [c3]", "claims": [
                {"text": "完善法规", "citations": ["c2"]},
                {"text": "这是转录原文", "citations": ["c3"]},
            ]}
        def semantic(question, claim, doc):
            return claim["text"] in doc["content"]
        result = QAWorkflow(self.retriever, generate, self.checker, semantic_checker=semantic,
                            initial_top_k=3, max_retries=1).run("两件事？")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["citations"], ["c2", "c3"])
        self.assertNotIn("其余内容暂缺少", result["answer"])
        self.assertEqual(len(calls), 2)

    def test_non_retryable_evidence_still_retries_once_on_citation_failure(self):
        calls = []
        def checker(question, docs):
            return {"sufficient": True, "reason": "all evidence present", "retryable": False}
        def generate(question, docs):
            calls.append(len(docs))
            if len(calls) == 1:
                return {"answer": "错引 [c1]", "claims": [{"text": "完善法规", "citations": ["c1"]}]}
            return {"answer": "完善法规 [c2]", "claims": [{"text": "完善法规", "citations": ["c2"]}]}
        def semantic(question, claim, doc):
            return claim["text"] in doc["content"]
        result = QAWorkflow(self.retriever, generate, checker, semantic_checker=semantic,
                            initial_top_k=2, max_retries=2).run("法规事项？")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["citations"], ["c2"])
        self.assertEqual(len(calls), 2)

    def retriever(self, question, meeting_id, top_k):
        docs = [d for d in DOCS if meeting_id is None or d["meeting_id"] == meeting_id]
        return docs[:top_k]

    @staticmethod
    def checker(question, docs):
        return bool(docs), "mock evidence review"

    def workflow(self, generator, checker=None):
        return QAWorkflow(
            self.retriever,
            generator,
            checker or self.checker,
            semantic_checker=lambda question, claim, doc: True,
            initial_top_k=1,
        )

    def test_single_evidence_and_chunk_time_are_preserved(self):
        def generate(question, docs):
            d = docs[0]
            return {"answer": f"{d['content']} [{d['chunk_id']}]", "claims": [{"text": d["content"], "citations": [d["chunk_id"]], "semantic_support": True}]}

        result = self.workflow(generate).run("Speaker_1 的文本和时间？", "m2")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["citations"], ["c3"])
        self.assertEqual(result["retrieval_results"][0]["start_time"], 0.0)
        self.assertEqual(result["retrieval_results"][0]["end_time"], 11.0)
        self.assertEqual([x["node"] for x in result["trace"] if x["node"] == "retrieve"], ["retrieve"] * 1)

    def test_meeting_filter_and_multiple_evidence(self):
        def retrieve(question, meeting_id, top_k):
            return [d for d in DOCS if d["meeting_id"] == meeting_id][:top_k]

        def generate(question, docs):
            return {"answer": "；".join(d["content"] for d in docs) + " [c1] [c2]", "claims": [{"text": "联合结论", "citations": ["c1", "c2"], "semantic_support": True}]}

        result = QAWorkflow(retrieve, generate, self.checker, semantic_checker=lambda q, c, d: True, initial_top_k=2).run("结论和行动项", "m1")
        self.assertEqual(result["status"], "answered")
        self.assertEqual({d["meeting_id"] for d in result["retrieval_results"]}, {"m1"})
        self.assertEqual(result["citations"], ["c1", "c2"])

    def test_multi_chunk_claim_uses_joint_semantic_check(self):
        seen = []
        def semantic(q, claim, doc):
            seen.append(doc["content"])
            return "\n" in doc["content"]
        def generate(q, docs):
            return {"answer": "跨片段句子 [c1] [c2]", "claims": [{"text": "跨片段句子", "citations": ["c1", "c2"]}]}
        result = QAWorkflow(self.retriever, generate, self.checker, semantic_checker=semantic, initial_top_k=2).run("跨片段")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(len(seen), 1)
        self.assertIn(DOCS[0]["content"], seen[0])
        self.assertIn(DOCS[1]["content"], seen[0])

    def test_meeting_scoped_answer_cannot_cite_other_meeting(self):
        def generate(question, docs):
            return {"answer": "跨会议引用 [c3]", "claims": [{"text": "跨会议", "citations": ["c3"], "semantic_support": True}]}

        result = self.workflow(generate).run("问题", "m1")
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["failure_reason"], "invalid_citation_id")

    def test_insufficient_evidence_abstains_after_two_retries(self):
        calls = []

        def retrieve(question, meeting_id, top_k):
            calls.append(top_k)
            return DOCS[:1]

        workflow = QAWorkflow(retrieve, lambda q, d: "never", evidence_checker=lambda q, d: (False, "not enough"), initial_top_k=1)
        result = workflow.run("无法回答的问题")
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["retry_count"], 1)
        self.assertEqual(calls, [1, 2])
        self.assertIn("未增加新的有效证据", result["evidence_reason"])

    def test_retry_expands_when_new_context_is_added(self):
        calls = []
        def retrieve(question, meeting_id, top_k):
            calls.append(top_k)
            return DOCS[:1] if top_k == 1 else DOCS[:2]
        def checker(question, docs):
            return {"sufficient": len(docs) >= 2, "reason": "joint evidence", "retryable": len(docs) < 2}
        workflow = QAWorkflow(retrieve, lambda q, d: {"answer": "联合回答 [c1] [c2]", "claims": [{"text": "联合回答", "citations": ["c1", "c2"]}]}, checker, semantic_checker=lambda q,c,d: True, initial_top_k=1)
        result = workflow.run("联合问题", "m1")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(calls, [1, 2])

    def test_complete_scope_negative_evidence_is_distinguished_from_incomplete_scope(self):
        complete = [dict(DOCS[0], chunk_index=0, source_version="v"), dict(DOCS[1], chunk_index=1, source_version="v")]
        incomplete = [dict(complete[1])]
        def retrieve_complete(q, m, k): return complete
        def retrieve_incomplete(q, m, k): return incomplete
        def checker(q, docs):
            return {"sufficient": len(docs) == 2, "reason": "complete scope contains no name", "retryable": len(docs) < 2}
        answer = lambda q, docs: {"answer": "当前范围未提供 [c1] [c2]", "claims": [{"text": "当前范围未提供", "citations": ["c1", "c2"]}]}
        result = QAWorkflow(retrieve_complete, answer, checker, semantic_checker=lambda q,c,d: True, initial_top_k=2).run("是否提供姓名", "m1")
        self.assertEqual(result["status"], "answered")
        result2 = QAWorkflow(retrieve_incomplete, answer, checker, semantic_checker=lambda q,c,d: True, initial_top_k=1).run("是否提供姓名", "m1")
        self.assertEqual(result2["status"], "abstained")

    def test_partial_evidence_retries_before_falling_back_to_partial_answer(self):
        calls = []

        def retrieve(question, meeting_id, top_k):
            calls.append(top_k)
            return DOCS[:top_k]

        def checker(question, docs):
            if len(docs) == 1:
                return {"sufficient": False, "partial": True, "reason": "only part found", "retryable": True}
            return {"sufficient": True, "partial": False, "reason": "all parts found", "retryable": False}

        def generate(question, docs):
            return {"answer": "完整回答 [c1] [c2]", "claims": [{"text": "完整回答", "citations": ["c1", "c2"]}]}

        result = QAWorkflow(retrieve, generate, checker, semantic_checker=lambda q, c, d: True, initial_top_k=1).run("多子问")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(calls, [1, 2])
        self.assertNotIn("其余内容暂缺少", result["answer"])

    def test_partial_evidence_falls_back_instead_of_abstaining_after_retry(self):
        def retrieve(question, meeting_id, top_k):
            return DOCS[:top_k]

        def checker(question, docs):
            if len(docs) == 1:
                return {"sufficient": False, "partial": True, "reason": "first part", "retryable": True}
            return {"sufficient": False, "partial": False, "reason": "diluted", "retryable": True}

        def generate(question, docs):
            return {"answer": "部分回答 [c1]", "claims": [{"text": "部分回答", "citations": ["c1"]}]}

        result = QAWorkflow(retrieve, generate, checker, semantic_checker=lambda q, c, d: True, initial_top_k=1, max_retries=1).run("多子问")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["citations"], ["c1"])
        self.assertIn("其余内容暂缺少", result["answer"])

    def test_non_retryable_evidence_abstains_without_extra_retrieval(self):
        calls = []

        def retrieve(question, meeting_id, top_k):
            calls.append(top_k)
            return DOCS[:1]

        workflow = QAWorkflow(retrieve, lambda q, d: "unused", evidence_checker=lambda q, d: {"sufficient": False, "reason": "question asks for absent identity", "retryable": False}, initial_top_k=1)
        result = workflow.run("完整姓名是什么？")
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(calls, [1])

    def test_invalid_chunk_id_retries_then_abstains(self):
        def generate(question, docs):
            return {"answer": "错误引用 [does-not-exist]", "claims": [{"text": "错误", "citations": ["does-not-exist"], "semantic_support": True}]}

        result = self.workflow(generate).run("问题")
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["failure_reason"], "invalid_citation_id")
        self.assertEqual(result["retry_count"], 2)

    def test_valid_id_without_semantic_support_is_rejected(self):
        def generate(question, docs):
            return {"answer": "阶段一期待错配 [c1]", "claims": [{"text": "并未由该证据支持", "citations": ["c1"], "semantic_support": False}]}

        result = QAWorkflow(self.retriever, generate, self.checker, semantic_checker=lambda q, c, d: False, initial_top_k=1).run("阶段一冻结案例")
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["failure_reason"], "invalid_or_missing_citation_support")

    def test_supported_claim_is_preserved_when_another_claim_is_rejected(self):
        def generate(question, docs):
            return {"answer": "完善法规 [c2]\n未获证实的预算 [c1]", "claims": [
                {"text": "完善法规", "citations": ["c2"]},
                {"text": "未获证实的预算", "citations": ["c1"]}]}

        workflow = QAWorkflow(self.retriever, generate, self.checker,
                              semantic_checker=lambda q, claim, doc: doc["chunk_id"] == "c2", initial_top_k=2)
        result = workflow.run("行动和预算是什么？", "m1")
        self.assertEqual(result["status"], "answered")
        self.assertIn("完善法规 [c2]", result["answer"])
        self.assertNotIn("未获证实的预算", result["answer"])
        self.assertEqual(result["citations"], ["c2"])
        self.assertTrue(all(check["semantic_support"] is True for check in result["citation_checks"]))

    def test_unknown_name_is_not_invented(self):
        def generate(question, docs):
            return {"answer": "当前片段没有完整姓名。[c3]", "claims": [{"text": "当前片段没有完整姓名", "citations": ["c3"], "semantic_support": True}]}

        result = self.workflow(generate).run("段校长的完整姓名是什么？", "m2")
        self.assertEqual(result["status"], "answered")
        self.assertNotIn("段校长的完整姓名是", result["answer"])

    def test_retriever_error_is_recorded_and_terminates(self):
        def broken(question, meeting_id, top_k):
            raise RuntimeError("backend unavailable")

        result = QAWorkflow(broken, lambda q, d: "unused", self.checker).run("问题")
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["failure_reason"], "retrieval_error")
        self.assertIn("backend unavailable", result["retrieval_error"])

    def test_generator_exception_is_safe(self):
        result = self.workflow(lambda q, d: (_ for _ in ()).throw(RuntimeError("llm unavailable"))).run("问题")
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["failure_reason"], "generation_error")

    def test_semantic_checker_exception_is_unknown_and_safe(self):
        def generate(question, docs):
            return {"answer": "回答 [c1]", "claims": [{"text": "回答", "citations": ["c1"], "semantic_support": True}]}

        def broken_semantics(question, claim, doc):
            raise RuntimeError("judge unavailable")

        result = QAWorkflow(self.retriever, generate, self.checker, semantic_checker=broken_semantics, initial_top_k=1).run("问题", "m1")
        self.assertEqual(result["status"], "abstained")
        self.assertIn("semantic_checker_error", result["failure_reason"])

    def test_retry_uses_fresh_citation_mapping(self):
        calls = []

        def retrieve(question, meeting_id, top_k):
            calls.append(top_k)
            return DOCS[:top_k]

        def generate(question, docs):
            if len(docs) == 1:
                return {"answer": "第一轮 [missing]", "claims": [{"text": "第一轮", "citations": ["missing"], "semantic_support": True}]}
            return {"answer": "第二轮 [c2]", "claims": [{"text": "第二轮", "citations": ["c2"], "semantic_support": True}]}

        result = QAWorkflow(retrieve, generate, self.checker, semantic_checker=lambda q, c, d: True, initial_top_k=1).run("问题")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["citations"], ["c2"])
        self.assertEqual(calls, [1, 2])

    def test_langgraph_compiled_path_when_dependency_is_available(self):
        try:
            from meeting_rag.agent import build_langgraph
            graph = build_langgraph(self.workflow(lambda q, d: {"answer": "回答 [c1]", "claims": [{"text": "回答", "citations": ["c1"], "semantic_support": True}]}))
        except RuntimeError as exc:
            self.skipTest(str(exc))
        result = graph.invoke({"question": "问题", "meeting_id": "m1", "retry_count": 0, "max_retries": 2, "trace": [], "top_k": 1})
        self.assertEqual(result["status"], "answered")

    def test_langgraph_retry_limit_is_two(self):
        try:
            from meeting_rag.agent import build_langgraph
            workflow = self.workflow(lambda q, d: {"answer": "错误 [missing]", "claims": [{"text": "错误", "citations": ["missing"], "semantic_support": True}]})
            graph = build_langgraph(workflow)
        except RuntimeError as exc:
            self.skipTest(str(exc))
        result = graph.invoke({"question": "问题", "meeting_id": "m1", "retry_count": 0, "max_retries": 2, "trace": [], "top_k": 1})
        self.assertEqual(result["status"], "abstained")
        self.assertEqual(result["retry_count"], 2)
        self.assertEqual([x["top_k"] for x in result["trace"] if x["node"] == "retrieve"], [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
