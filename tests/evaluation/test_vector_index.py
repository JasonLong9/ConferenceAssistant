import unittest

from evaluation.vector_index import FrozenVectorIndex


class FakeEmbedding:
    identity = "fake-512"
    model_path = __file__
    tokenizer_path = __file__

    def __call__(self, texts):
        vectors = []
        for text in texts:
            vector = [0.0] * 512
            vector[0] = 1.0 if "a" in text.lower() else 0.0
            vector[1] = 1.0 if "b" in text.lower() else 0.0
            norm = sum(x * x for x in vector) ** 0.5 or 1.0
            vectors.append([x / norm for x in vector])
        return vectors


class VectorIndexTests(unittest.TestCase):
    def setUp(self):
        self.chunks = [
            {"chunk_id": "z", "meeting_id": "m1", "content": "a"},
            {"chunk_id": "a", "meeting_id": "m1", "content": "a"},
            {"chunk_id": "b", "meeting_id": "m2", "content": "b"},
        ]

    def test_filter_and_stable_tie_order(self):
        index = FrozenVectorIndex(self.chunks, model=FakeEmbedding()).build()
        result = index.search("a", meeting_id="m1", top_k=5)
        self.assertEqual([r["chunk_id"] for r in result], ["a", "z"])
        self.assertTrue(all(r["meeting_id"] == "m1" for r in result))

    def test_index_is_512_and_fingerprint_stable(self):
        first = FrozenVectorIndex(self.chunks, model=FakeEmbedding()).build()
        second = FrozenVectorIndex(self.chunks, model=FakeEmbedding()).build()
        self.assertEqual(first.vectors.shape, (3, 512))
        self.assertEqual(first.index_fingerprint, second.index_fingerprint)


if __name__ == "__main__":
    unittest.main()
