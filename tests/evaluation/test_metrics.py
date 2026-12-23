import unittest

from evaluation.metrics import aggregate, ndcg_at_k, ranking_metrics


class MetricTests(unittest.TestCase):
    def test_multiple_relevant_and_partial_recall(self):
        value = ranking_metrics(["a", "x", "b"], ["a", "b"], 2)
        self.assertEqual(value["hit"], 1)
        self.assertEqual(value["recall"], 0.5)
        self.assertEqual(value["mrr"], 1.0)
        self.assertAlmostEqual(value["ndcg"], 1.0 / (1.0 + 1.0 / 1.584962500721156), places=4)

    def test_miss_and_k_larger_than_results(self):
        value = ranking_metrics(["x"], ["a"], 5)
        self.assertEqual(value, {"hit": 0, "recall": 0.0, "mrr": 0.0, "ndcg": 0.0})

    def test_ndcg_at_5_graded_and_perfect(self):
        self.assertAlmostEqual(ndcg_at_k(["a", "b", "x"], ["a", "b"], 5), 1.0)
        self.assertLess(ndcg_at_k(["x", "a", "b"], ["a", "b"], 5), 1.0)
        self.assertIsNone(ndcg_at_k(["a"], [], 5))

    def test_tie_order_is_external_to_metrics(self):
        self.assertEqual(ranking_metrics(["b", "a"], ["a"], 1)["hit"], 0)

    def test_unanswerable_is_excluded_but_counted(self):
        rows = [
            {"expected_behavior": "answer", "category": "single_fact", "ranked_ids": ["a"], "relevant_chunk_ids": ["a"]},
            {"expected_behavior": "refuse", "category": "unanswerable", "ranked_ids": ["a"], "relevant_chunk_ids": []},
        ]
        result = aggregate(rows, k=1)
        self.assertEqual(result["answerable_count"], 1)
        self.assertEqual(result["unanswerable_count"], 1)
        self.assertEqual(result["metric_count"], 1)


if __name__ == "__main__":
    unittest.main()
