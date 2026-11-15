import unittest

from meeting_rag.hybrid import rrf_fuse


def chunk(chunk_id, meeting_id="m1"):
    return {"chunk_id": chunk_id, "meeting_id": meeting_id, "content": "text", "source_type": "minutes",
            "speaker_id": None, "start_time": None, "end_time": None}


def result(chunk_id, rank, distance=0.2, score=2.0):
    return {"chunk_id": chunk_id, "rank": rank, "distance": distance, "bm25_score": score}


class HybridTests(unittest.TestCase):
    def test_vector_list_position_contributes_when_rank_is_absent(self):
        vector = [{"chunk_id": "a", "distance": .1}, {"chunk_id": "b", "distance": .2}]
        output = rrf_fuse(vector, [result("b", 1), result("a", 2)], [chunk("a"), chunk("b")])
        self.assertAlmostEqual(output[0]["rrf_score"], 1 / 61 + 1 / 62)
        self.assertEqual({r["vector_rank"] for r in output}, {1, 2})
        self.assertNotIn("rank", vector[0])
        for rank in (0, -1, None, True, 1.5):
            with self.assertRaises(ValueError):
                rrf_fuse([dict(vector[0], rank=rank)], [], [chunk("a")])

    def test_identical_lists_deduplicate_and_sum(self):
        output = rrf_fuse([result("a", 1), result("b", 2)], [result("a", 1), result("b", 2)], [chunk("a"), chunk("b")])
        self.assertEqual([item["chunk_id"] for item in output], ["a", "b"])
        self.assertAlmostEqual(output[0]["rrf_score"], 2 / 61)
        self.assertEqual(len(output), 2)

    def test_partial_overlap_and_one_sided_zero_contribution(self):
        output = rrf_fuse([result("a", 1), result("x", 2)], [result("a", 1), result("b", 2)], [chunk("a"), chunk("x"), chunk("b")])
        values = {item["chunk_id"]: item for item in output}
        self.assertAlmostEqual(values["x"]["rrf_score"], 1 / 62)
        self.assertIsNone(values["x"]["bm25_rank"])
        self.assertAlmostEqual(values["b"]["rrf_score"], 1 / 62)
        self.assertIsNone(values["b"]["vector_rank"])

    def test_tie_uses_chunk_id(self):
        output = rrf_fuse([result("b", 1)], [result("a", 1)], [chunk("a"), chunk("b")])
        self.assertEqual([item["chunk_id"] for item in output], ["a", "b"])

    def test_unknown_and_cross_meeting_are_rejected_by_corpus(self):
        with self.assertRaises(ValueError):
            rrf_fuse([result("x", 1)], [], [chunk("a")])

    def test_filter_candidates_before_fusion(self):
        output = rrf_fuse([dict(result("a", 1), meeting_id="m1"), dict(result("b", 2), meeting_id="m2")],
                          [dict(result("a", 1), meeting_id="m1"), dict(result("b", 2), meeting_id="m2")],
                          [chunk("a", "m1"), chunk("b", "m2")], meeting_id="m1")
        self.assertEqual({item["meeting_id"] for item in output}, {"m1"})


if __name__ == "__main__":
    unittest.main()
