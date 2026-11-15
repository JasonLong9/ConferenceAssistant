import json
import math
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from meeting_rag.chunks import build_chunks
from meeting_rag.importers import load_meeting
from meeting_rag.service import RagService
from meeting_rag.vectors import ChromaIndex, HashEmbedding


def segment(start=0, end=2, text="预算确定为十万元", speaker="Speaker_1"):
    return SimpleNamespace(start_time=start, end_time=end, text=text, speaker_id=speaker, confidence=0.9)


class ChunkTests(unittest.TestCase):
    def test_sort_boundaries_and_long_segment(self):
        rows = [segment(7, 9, "乙"), segment(0, 2, "甲"), segment(2, 4, "很长的完整原始片段")]
        chunks = build_chunks("a", "会议", rows, max_chars=3, max_pause_seconds=2)
        self.assertEqual([(c.start_time, c.end_time) for c in chunks], [(0, 2), (2, 4), (7, 9)])
        self.assertEqual(chunks[1].content, "很长的完整原始片段")

    def test_merge_switch_pause_empty_nested(self):
        rows = [segment(), segment(2, 3, "追加"), segment(3, 4, "换人", "S2"),
                segment(9, 10, "停顿", "S2"), segment(11, 12, "  ", "S2")]
        chunks = build_chunks("a", "会议", rows)
        self.assertEqual([(c.start_time, c.end_time, c.speaker_id) for c in chunks],
                         [(0, 3, "Speaker_1"), (3, 4, "S2"), (9, 10, "S2")])
        nested = build_chunks("a", "会议", [segment(0, 10), segment(1, 2)])
        self.assertEqual(len(nested), 2)

    def test_invalid_time_and_parameters(self):
        for s in [segment(-1), segment(3, 2), segment(math.nan), segment(end=math.inf)]:
            with self.assertRaises(ValueError):
                build_chunks("a", "会议", [s])
        for n in [0, -1, True, 2.5]:
            with self.assertRaises(ValueError):
                build_chunks("a", "会议", max_chars=n)

    def test_stable_versions_and_nullable_minutes(self):
        a = build_chunks("a", "会议", [segment()], "纪要内容")
        self.assertEqual(a, build_chunks("a", "会议", [segment()], "纪要内容"))
        self.assertNotEqual(a[0].source_version, build_chunks("a", "会议", [segment()], "改动")[0].source_version)
        self.assertNotEqual(a[0].source_version, build_chunks("a", "会议", [segment()], "纪要内容", max_chars=300)[0].source_version)
        self.assertNotIn("start_time", a[-1].metadata())
        self.assertIsNone(a[-1].speaker_id)

    def test_reject_speaker_only_timeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "timeline.json"
            p.write_text(json.dumps([dict(speaker="S1", start=0, end=2)]))
            with self.assertRaises(ValueError):
                load_meeting("a", "会议", segments_path=p)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.index = ChromaIndex(self.path / "chroma", HashEmbedding())
        self.service = RagService(self.path / "chunks.sqlite3", self.index)
        self.chunks = build_chunks("a", "预算会", [segment()], "预算十万元")

    def tearDown(self):
        self.service.close()
        # Chroma owns native file handles on Windows until process shutdown.
        self.tmp._finalizer.detach()

    def test_idempotent_replace_filter_restart_delete(self):
        self.assertEqual(self.service.ingest_chunks(self.chunks), 2)
        self.service.ingest_chunks(self.chunks)
        self.assertEqual(self.index.collection.count(), 2)
        self.service.ingest_chunks(build_chunks("b", "另一会议", [segment(text="预算为一百万元")]))
        self.assertEqual({r["meeting_id"] for r in self.service.search("预算", "a")}, {"a"})
        self.assertEqual({r["meeting_id"] for r in self.service.search("预算")}, {"a", "b"})
        new = build_chunks("a", "预算会", [segment(text="预算改为二十万元")])
        self.service.ingest_chunks(new)
        self.assertEqual(self.index.collection.count(), 2)
        self.assertEqual([r["chunk_id"] for r in self.service.search("预算", "a")], [new[0].chunk_id])
        self.service.close()
        self.service = RagService(self.path / "chunks.sqlite3", ChromaIndex(self.path / "chroma", HashEmbedding()))
        self.assertEqual(self.service.search("预算", "a")[0]["content"], new[0].content)
        self.service.delete_meeting("a")
        with self.assertRaises(KeyError):
            self.service.search("预算", "a")
        self.assertEqual(self.index.collection.count(), 1)

    def test_failed_index_keeps_old_ready_and_retry_cleans_staging(self):
        self.service.ingest_chunks(self.chunks)
        new = build_chunks("a", "预算会", [segment(text="新预算")])
        original = self.index.verify
        def fail(*args):
            raise RuntimeError("simulated post-write failure")
        self.index.verify = fail
        with self.assertRaises(RuntimeError):
            self.service.ingest_chunks(new)
        self.assertEqual({r["chunk_id"] for r in self.service.search("预算", "a")}, {c.chunk_id for c in self.chunks})
        row = self.service.db.execute("SELECT status,error FROM meetings WHERE meeting_id='a'").fetchone()
        self.assertEqual(tuple(row), ("failed", "RuntimeError"))
        self.index.verify = original
        self.service.ingest_chunks(new)
        self.assertEqual(self.index.collection.count(), 1)

    def test_provenance_and_citations(self):
        self.service.ingest_chunks(self.chunks)
        response = self.service.answer("预算", "a", generator=lambda q, e: "预算是十万元[S1]。")
        self.assertEqual(response["sources"][0]["chunk_id"], self.service.search("预算", "a")[0]["chunk_id"])
        for output in ["编造[S99]", "没有引用", "", "[S0]"]:
            with self.assertRaises(ValueError):
                self.service.answer("预算", "a", generator=lambda q, e: output)
        self.assertEqual(self.service.answer("预算", "a")["mode"], "extractive")

    def test_invalid_inputs_empty_store_and_version_mutation(self):
        self.assertEqual(self.service.search("预算"), [])
        self.assertEqual(self.service.answer("预算")["sources"], [])
        for k in [0, -1, True, 101, 1.5]:
            with self.assertRaises(ValueError):
                self.service.search("预算", top_k=k)
        with self.assertRaises(ValueError):
            self.service.search(" ")
        self.service.ingest_chunks(self.chunks)
        with self.assertRaises(ValueError):
            self.service.ingest_chunks([replace(self.chunks[0], start_time=1), self.chunks[1]])
        with self.assertRaises(ValueError):
            self.service.ingest_chunks([])


if __name__ == "__main__":
    unittest.main()
