import unittest

from scripts.evaluate_benchmark_v3 import reference_alignment


class ResolutionScoringTests(unittest.TestCase):
    def test_duplicate_output_does_not_count_twice(self):
        annotations = [{"id": "D1", "must_include": [["预算"], ["100万"]]},
                       {"id": "D2", "must_include": [["上线"], ["周五"]]}]
        score = reference_alignment(["预算100万", "预算100万", "周五上线"], annotations)
        self.assertEqual(score["matched"], 2)
        self.assertEqual(score["precision"], 0.6667)
        self.assertEqual(score["recall"], 1.0)

    def test_one_row_cannot_match_two_reference_items(self):
        annotations = [{"must_include": [["预算"]]}, {"must_include": [["上线"]]}]
        self.assertEqual(reference_alignment(["预算和上线"], annotations)["matched"], 1)

    def test_empty_control_has_no_f1(self):
        self.assertIsNone(reference_alignment([], [])["f1"])
