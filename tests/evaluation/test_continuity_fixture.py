import json
import tempfile
import unittest
from pathlib import Path

from meeting_rag.decision_graph import DecisionGraphStore
from meeting_rag.workspace_meta import WorkspaceMetaStore

FIXTURE_PATH = Path(__file__).resolve().parents[2] / "eval_data" / "p1_continuity_and_review.json"


class ContinuityFixtureTests(unittest.TestCase):
    def test_continuity_evaluation_cases_and_review_metadata(self):
        data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        # Honest metadata: never claim independent human review that has not occurred.
        status = data["annotation_status"]
        self.assertIn("human_review_status", status)
        self.assertIsInstance(status["reviewer_count"], int)
        self.assertGreaterEqual(len(data["public_sources"]), 3)

        for case in data["continuity_cases"]:
            with self.subTest(case=case["id"]):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    dg = DecisionGraphStore(root / "decisions.sqlite3")
                    meta = WorkspaceMetaStore(root / "meta.sqlite3")
                    for pid in case["projects"]:
                        dg.create_project(pid, project_id=pid)
                    for row in case["timeline"]:
                        dg.bind_meeting(row["project_id"], row["meeting_id"], row["meeting_date"], sequence_no=row["sequence_no"])
                    created = {}
                    for act in case["actions"]:
                        if len(created) == 2:
                            self.assertEqual(dg.stalled_actions(meta, min_meetings=3), [])
                        related = created[act["link_to"]]["item_id"] if act.get("link_to") else None
                        created[act["key"]] = meta.create_action(
                            act["meeting_id"], act["title"], owner=act["owner"],
                            status=act["status"], related_item_id=related,
                        )
                    stalled = dg.stalled_actions(meta, min_meetings=3)
                    self.assertEqual([r["title"] for r in stalled], case["expected_stalled_titles"])
                    for title, expected_mids in case.get("expected_streak_meetings", {}).items():
                        matched = next(r for r in stalled if r["title"] == title)
                        self.assertEqual([m["meeting_id"] for m in matched["meetings"]], expected_mids)


if __name__ == "__main__":
    unittest.main()
