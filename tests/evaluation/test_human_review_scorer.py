import json
import tempfile
import unittest
from pathlib import Path

from scripts.score_human_review import (
    audit_checklist_gaps,
    cohen_kappa,
    export_blind_sheet,
    render_review_html,
    score_double_blind,
)


class HumanReviewScorerTests(unittest.TestCase):
    def test_export_blinds_and_scores_independent_reviewers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "report.json"
            report.write_text(json.dumps({
                "model": "secret-model-name",
                "minutes": {
                    "m1": {
                        "minutes": {
                            "决定": [{"text": "预算上限128万元", "segments": [1, 2]}],
                            "待办": [
                                {"text": "法务局提交改选报告", "segments": [3]},
                                {"text": "重复项", "segments": [3]},
                            ],
                        }
                    }
                },
            }, ensure_ascii=False), encoding="utf-8")
            out = root / "sheet.json"
            sheet = export_blind_sheet(report, out, seed=7)
            self.assertTrue(sheet["blinded"])
            self.assertNotIn("secret-model-name", out.read_text(encoding="utf-8"))
            self.assertEqual(len(sheet["items"]), 3)

            r1 = json.loads(json.dumps(sheet))
            r2 = json.loads(json.dumps(sheet))
            r1["reviewer_id"] = "reviewer-a"
            r2["reviewer_id"] = "reviewer-a"
            with self.assertRaises(ValueError):
                score_double_blind(r1, r2)

            r2["reviewer_id"] = "reviewer-b"
            for row1, row2 in zip(r1["items"], r2["items"]):
                if row1["predicted_category"] == "决定":
                    row1["human_label"] = "valid_decision"
                    row2["human_label"] = "valid_decision"
                elif row1["text"] == "重复项":
                    row1["human_label"] = "duplicate"
                    row2["human_label"] = "duplicate"
                else:
                    row1["human_label"] = "valid_action"
                    row2["human_label"] = "wrong_category"

            result = score_double_blind(r1, r2)
            self.assertEqual(result["reviewer_count"], 2)
            self.assertEqual(result["agreed_items"], 2)
            self.assertEqual(len(result["disagreements"]), 1)
            self.assertEqual(result["agreed_semantic_precision"]["决定"], 1.0)
            self.assertEqual(result["agreed_semantic_precision"]["待办"], 0.0)
            # p_o = 2/3, p_e = (1/3)*(1/3) + (1/3)*(1/3) = 2/9 -> kappa = (4/9)/(7/9) = 4/7
            self.assertAlmostEqual(result["cohen_kappa"], round(4 / 7, 4), places=4)

    def test_cohen_kappa_perfect_agreement(self):
        self.assertEqual(cohen_kappa([("valid_action", "valid_action"), ("duplicate", "duplicate")]), 1.0)
        self.assertIsNone(cohen_kappa([("valid_action", "valid_action")] * 2))
        self.assertIsNone(cohen_kappa([]))

    def test_duplicate_candidates_and_mismatched_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            row = {"text": "提交方案", "segments": [0]}
            path.write_text(json.dumps({"minutes": {"m": {"minutes": {"待办": [row, row]}}}}), "utf8")
            sheet = export_blind_sheet(path, path.with_name("sheet.json"),
                                       sources={"m": [{"text": "请提交方案", "task_id": "private"}]})
        first, second = sheet["items"]
        self.assertNotEqual(first["item_id"], second["item_id"])
        self.assertEqual(first["evidence"], [{"index": 0, "text": "请提交方案"}])
        first["human_label"] = second["human_label"] = "valid_action"
        a = dict(sheet, reviewer_id="a")
        b = dict(sheet, reviewer_id="b")
        self.assertEqual(score_double_blind(a, b)["items_total"], 2)
        for items in ([], [first, second, second], [first, dict(second, text="不同内容")]):
            with self.assertRaises(ValueError):
                score_double_blind(a, dict(b, items=items))

    def test_render_review_html_escapes_script_tags_and_is_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sheet = {
                "schema_version": "1.0",
                "blinded": True,
                "reviewer_id": "",
                "allowed_labels": ["valid_decision", "valid_action", "wrong_category", "duplicate", "tentative_or_false", "unsupported"],
                "instructions": "请核查原文",
                "items": [{
                    "item_id": "hr-test1",
                    "meeting_key": "m1",
                    "predicted_category": "待办",
                    "text": "提交报告</script><img src=x onerror=alert(1)>",
                    "segments": [0],
                    "human_label": None,
                    "notes": "",
                    "evidence": [{"index": 0, "text": "周五提交报告", "start": 12.5, "end": 18.0}],
                }],
            }
            out = render_review_html(sheet, root / "review.html", title="测试<标题>")
            content = out.read_text(encoding="utf-8")
            self.assertNotIn("https://", content)
            self.assertNotIn("http://", content)
            self.assertNotIn("</script><img", content)
            self.assertIn("\\u003c/script>", content)
            self.assertIn("hr-test1", content)
            self.assertIn("测试&lt;标题&gt;", content)

    def test_audit_checklist_gaps_separates_missed_and_duplicate_hints(self):
        report = {
            "minutes": {
                "m1": {
                    "minutes": {
                        "要点": [{"text": "讨论新项目合作方案", "segments": [1]}],
                        "决定": [{"text": "预算128万元", "segments": [0]}],
                        "待办": [
                            {"text": "法务局提交改选报告并核查性别比例", "segments": [2, 3]},
                            {"text": "法务局提交改选报告", "segments": [2, 3]},
                            {"text": "市场部维护线上客户渠道", "segments": [5]},
                        ],
                    }
                }
            }
        }
        manifest = {
            "minutes_benchmark": {
                "m1": {
                    "decisions": [{"id": "D1", "must_include": [["128万"]]}],
                    "actions": [
                        {"id": "A1", "must_include": [["法务局"], ["改选"]]},
                        {"id": "A2", "must_include": [["新项目"], ["合作"]]},
                    ],
                }
            }
        }
        gap = audit_checklist_gaps(report, manifest)
        self.assertEqual(gap["method"], "algorithmic_triage_not_human_review")
        self.assertEqual(gap["summary"]["决定"]["matched"], 1)
        self.assertEqual(gap["summary"]["待办"]["matched"], 1)
        self.assertEqual(gap["summary"]["待办"]["missed"], 1)
        self.assertEqual(gap["summary"]["待办"]["candidate_duplicate"], 1)
        self.assertEqual(gap["summary"]["待办"]["needs_human_review"], 1)
        missed = gap["by_meeting"]["m1"]["missed_references"][0]
        self.assertEqual(missed["ref_id"], "A2")
        self.assertTrue(missed["in_key_points"])

    def test_overlap_pairs_are_undirected_and_missing_meetings_are_rejected(self):
        row = {"text": "提交项目进展报告", "segments": [1]}
        report = {"minutes": {"m": {"minutes": {"待办": [row, row]}}}}
        manifest = {"minutes_benchmark": {"m": {"actions": []}}}
        actions = audit_checklist_gaps(report, manifest)["summary"]["待办"]
        self.assertEqual(actions["candidate_duplicate"], 2)
        self.assertEqual(actions["unique_overlap_pairs"], 1)
        manifest["minutes_benchmark"]["missing"] = {"actions": []}
        with self.assertRaisesRegex(ValueError, "manifest"):
            audit_checklist_gaps(report, manifest)


if __name__ == "__main__":
    unittest.main()
