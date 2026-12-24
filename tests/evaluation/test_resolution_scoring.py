import unittest

from scripts.evaluate_benchmark_v3 import ROOT, load_manifest, reference_alignment


class ResolutionScoringTests(unittest.TestCase):
    def test_proposed_revision_keeps_frozen_inputs_and_strict_terms(self):
        draft = load_manifest(ROOT / "eval_data/benchmark_v3_2_proposed.json")
        prior = load_manifest(ROOT / "eval_data/benchmark_v3_1_expanded.json")
        self.assertEqual(draft["pricing_cny_per_million"], prior["pricing_cny_per_million"])
        self.assertNotEqual(draft["version"], prior["version"])
        for key, cat in [("aishell_clothing", "decisions"), ("aishell_closing", "actions")]:
            self.assertEqual(draft["minutes_benchmark"][key][cat][0]["must_include"],
                             prior["minutes_benchmark"][key][cat][0]["must_include"])
        city = draft["minutes_benchmark"]["taipei_agenda"]
        self.assertFalse(city["decisions"])
        self.assertEqual(reference_alignment(["保务局下次报告国赔改选"], city["actions"])["matched"], 0)

    def test_expansion_is_separate_from_frozen_controls(self):
        expanded = load_manifest(ROOT / "eval_data/benchmark_v3_1_expanded.json")
        frozen = load_manifest(ROOT / "eval_data/benchmark_v3.json")
        self.assertNotEqual(expanded["version"], frozen["version"])
        for manifest, counts in [(frozen, [7, 17]), (expanded, [9, 25])]:
            specs = manifest["minutes_benchmark"]
            self.assertEqual([sum(len(s[c]) for s in specs.values()) for c in ("decisions", "actions")], counts)
            for k in ("aishell_fresh", "aishell_bakery", "aishell_daily"):
                self.assertEqual(specs[k], frozen["minutes_benchmark"][k])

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
