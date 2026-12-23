import unittest

from meeting_rag.retrieval import (
    classify_complexity,
    entity_coverage,
    estimate_confidence,
    plan_retrieval,
)


class AdaptiveRAGTests(unittest.TestCase):
    def test_classify_complexity_categories(self):
        self.assertEqual(classify_complexity("身份证号是多少？"), "refusal_probe")
        self.assertEqual(classify_complexity("星港项目预算上限变更过程和最新决定？", selected_meeting_count=3), "temporal_evolution")
        self.assertEqual(classify_complexity("星港和南湾是否属于同一个决定？", selected_meeting_count=2), "comparison")
        self.assertEqual(classify_complexity("果蔬区层数上限？另外日化区满赠什么？"), "multi_part")
        self.assertEqual(classify_complexity("纯奶保质期多久？"), "simple_fact")

    def test_entity_coverage_folds_traditional_script(self):
        docs = [{"content": "修法應該由內政部提出並送行政院會。", "score": 0.03, "score_type": "rrf_score"}]
        cov = entity_coverage("内政部修法", docs)
        self.assertGreaterEqual(cov, 0.75)
        conf = estimate_confidence("内政部修法", docs)
        self.assertGreater(conf, 0.55)

    def test_plan_retrieval_gates_reranker_by_retry_and_confidence(self):
        # Refusal probe stays lean and fast without reranking
        p_ref = plan_retrieval("参会人身份证号是多少？", initial_top_k=3, has_reranker=True)
        self.assertEqual(p_ref.mode, "hybrid")
        self.assertFalse(p_ref.trigger_rerank)
        self.assertLessEqual(p_ref.top_k, 3)

        # First pass simple fact avoids rerank cost
        p_simple = plan_retrieval("纯奶保质期多少天？", initial_top_k=3, has_reranker=True)
        self.assertEqual(p_simple.mode, "hybrid")
        self.assertFalse(p_simple.trigger_rerank)

        # Complex low-confidence previous docs escalate early to rerank
        weak = [{"content": "无关天气讨论", "score": 0.01, "score_type": "rrf_score", "meeting_id": "m1"}]
        p_weak = plan_retrieval(
            "星港预算变更过程如何？", initial_top_k=3, selected_meeting_count=3,
            previous_docs=weak, has_reranker=True,
        )
        self.assertEqual(p_weak.mode, "rerank")
        self.assertTrue(p_weak.trigger_rerank)

        # Retry always escalates to rerank when available
        p_retry = plan_retrieval("星港和南湾是否不同？", initial_top_k=3, top_k=6, selected_meeting_count=2, retry_count=1, has_reranker=True)
        self.assertEqual(p_retry.mode, "rerank")
        self.assertTrue(p_retry.trigger_rerank)
        self.assertGreaterEqual(p_retry.top_k, 6)

    def test_intra_attempt0_confidence_gated_rerank_in_real_graph(self):
        from meeting_rag.real_agent import build_real_graph

        calls = []

        class FakeService:
            retrieval = "adaptive"
            reranker = object()

            def search(self, query, meeting_id, top_k, *, allowed_meeting_ids, mode):
                calls.append((meeting_id, mode))
                # Weak unrelated hit with low entity coverage -> MUST trigger attempt-0 rerank immediately!
                return [{"chunk_id": f"{meeting_id}-{mode}", "meeting_id": meeting_id, "content": "天气不错",
                         "score": 0.01, "score_type": "rrf_score", "retrieval_method": mode}]

        class FakeClient:
            def __init__(self):
                self.resps = [
                    {"sufficient": True, "retryable": False},
                    {"answer": "ok", "claims": [{"text": "ok", "citations": ["m1-rerank"]}]},
                    {"supported": True},
                ]

            def complete_json(self, system, user):
                return self.resps.pop(0)

        scope = frozenset({"m1", "m2"})
        graph = build_real_graph(FakeService(), FakeClient(), initial_top_k=3, max_retries=0,
                                 allowed_meeting_ids=scope, selected_meeting_ids=("m1", "m2"))
        res = graph.invoke({"question": "星港和南湾的预算变更冲突如何？", "meeting_id": None, "trace": [], "retry_count": 0})
        self.assertEqual(res["status"], "answered")
        modes = [m for _, m in calls]
        self.assertIn("hybrid", modes)
        self.assertIn("rerank", modes)


if __name__ == "__main__":
    unittest.main()
