import unittest

from meeting_rag.bm25 import BM25Index, tokenize


class BM25Tests(unittest.TestCase):
    def setUp(self):
        self.chunks = [
            {"chunk_id": "z", "meeting_id": "m1", "content": "中央电视台 Speaker_1 22"},
            {"chunk_id": "a", "meeting_id": "m1", "content": "中央电视台 Speaker_0 22"},
            {"chunk_id": "b", "meeting_id": "m2", "content": "其他内容"},
        ]

    def test_tokenizer_preserves_chinese_identifiers_and_numbers(self):
        tokens = tokenize("Speaker_0 中国22省份")
        self.assertIn("speaker_0", tokens)
        self.assertIn("22", tokens)
        self.assertIn("中国", tokens)
        self.assertIn("省份", tokens)

    def test_filter_and_metadata(self):
        index = BM25Index(self.chunks)
        results = index.search("Speaker_1", meeting_id="m1", top_k=5)
        self.assertEqual([r["chunk_id"] for r in results], ["z", "a"])
        self.assertTrue(all(r["meeting_id"] == "m1" for r in results))
        self.assertEqual(results[0]["rank"], 1)
        self.assertEqual(results[0]["content"], self.chunks[0]["content"])

    def test_tie_uses_chunk_id(self):
        index = BM25Index(self.chunks)
        results = index.search("不存在", top_k=3)
        self.assertEqual([r["chunk_id"] for r in results], ["a", "b", "z"])

    def test_fingerprint_is_stable(self):
        self.assertEqual(BM25Index(self.chunks).index_fingerprint, BM25Index(self.chunks).index_fingerprint)

    def test_simplified_query_matches_traditional_chunk(self):
        chunks = [
            {"chunk_id": "t1", "meeting_id": "m1", "content": "修法應該由內政部提出並送行政院會。"},
            {"chunk_id": "t2", "meeting_id": "m1", "content": "今日天氣晴朗。"},
        ]
        index = BM25Index(chunks)
        results = index.search("内政部修法", meeting_id="m1", top_k=2)
        self.assertEqual(results[0]["chunk_id"], "t1")
        self.assertGreater(results[0]["bm25_score"], 0)


if __name__ == "__main__":
    unittest.main()
