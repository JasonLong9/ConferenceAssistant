from contextlib import closing
from tempfile import TemporaryDirectory
import unittest
from pathlib import Path

from meeting_rag.chunks import build_chunks
from meeting_rag.service import RagService


class _VectorIndex:
    identity = "test-vector"

    def __init__(self):
        self.docs = {}

    def upsert(self, chunks, snapshot):
        self.docs.update({chunk.chunk_id: snapshot for chunk in chunks})

    def verify(self, chunks, snapshot):
        assert all(self.docs[c.chunk_id] == snapshot for c in chunks)

    def delete(self, ids):
        for key in ids:
            self.docs.pop(key)

    def search(self, query, snapshots, top_k):
        return [(key, 0.5) for key, version in self.docs.items() if version in snapshots][:top_k]


class _Reranker:
    def score_pairs(self, pairs):
        return [float("deadline" in document) for _, document in pairs]


class RetrievalModesTest(unittest.TestCase):
    def test_vector_candidates_are_loaded_in_one_query_and_scopes_are_cached(self):
        with TemporaryDirectory() as tmp, closing(
            RagService(Path(tmp) / 'chunks.db', _VectorIndex())
        ) as service:
            for meeting in ('one', 'two'):
                service.ingest_chunks(build_chunks(meeting, meeting, [
                    dict(start_time=4, end_time=10, text='release deadline', speaker_id='S1'),
                ], minutes='release approved'))
            statements = []
            service.db.set_trace_callback(statements.append)
            self.assertEqual(len(service.search('release', 'one', mode='vector')), 2)
            self.assertEqual(sum('FROM chunks WHERE chunk_id IN' in sql for sql in statements), 1)
            statements.clear()
            for meeting in ('one', 'two', 'one'):
                hits = service.search('release', meeting, mode='bm25')
                self.assertEqual({hit['meeting_id'] for hit in hits}, {meeting})
            self.assertEqual(sum('SELECT * FROM chunks WHERE snapshot IN' in sql for sql in statements), 2)

    def test_scope_provenance_and_snapshot_replacement(self):
        with TemporaryDirectory() as tmp, closing(
            RagService(Path(tmp) / "chunks.db", _VectorIndex(), reranker=_Reranker())
        ) as service:
            one = build_chunks("one", "Meeting one", [
                dict(start_time=4, end_time=10, text="release deadline Friday", speaker_id="S1"),
            ], minutes="release approved")
            two = build_chunks("two", "Meeting two", minutes="release deadline confidential")
            for chunks in (one, two):
                service.ingest_chunks(chunks)
            for mode in ("vector", "bm25", "hybrid", "rerank"):
                hits = service.search("release", mode=mode, allowed_meeting_ids=["one"])
                self.assertEqual({hit["meeting_id"] for hit in hits}, {"one"})
                self.assertTrue(all(hit["retrieval_method"] == mode for hit in hits))
            hit = service.search("release", "one", 1, mode="rerank")[0]
            self.assertEqual((hit["speaker_id"], hit["start_time"], hit["end_time"]), ("S1", 4, 10))
            self.assertEqual(service.search("absent", "one", mode="bm25"), [])
            updated = build_chunks("one", "Meeting one", minutes="release cancelled")
            service.ingest_chunks(updated)
            self.assertEqual([hit["chunk_id"] for hit in service.search("release", "one", mode="hybrid")],
                             [updated[0].chunk_id])
