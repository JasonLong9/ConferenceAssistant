"""Offline replay against the committed report from an actual audio run."""
import json
import unittest
from dataclasses import asdict
from pathlib import Path

from meeting_rag.chunks import build_chunks


class RealTranscriptLineageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads((Path(__file__).resolve().parents[2] / "docs/real_transcript_demo.json").read_text(encoding="utf-8"))

    def test_builder_replays_actual_asr_segments(self):
        r = self.report
        chunks = build_chunks("real-arbitration-excerpt", "河北人设仲裁需求会：真实音频开头片段",
                              r["original_segments"], max_chars=300, max_pause_seconds=3)
        self.assertEqual([asdict(c) for c in chunks], r["chunks"])
        original = {s["segment_id"]: s for s in r["original_segments"]}
        seen = []
        for chunk in chunks:
            ids = r["chunk_to_segment_ids"][chunk.chunk_id]
            seen.extend(ids)
            group = [original[i] for i in ids]
            self.assertEqual(chunk.content, "\n".join(s["text"].strip() for s in group))
            self.assertEqual((chunk.start_time, chunk.end_time), (group[0]["start_time"], group[-1]["end_time"]))
            self.assertTrue(all(s["speaker_id"] == chunk.speaker_id for s in group))
        self.assertEqual(sorted(seen), sorted(original))
        self.assertEqual(len(seen), len(set(seen)))

    def test_retrieved_and_final_sources_are_same_original_data(self):
        r = self.report
        chunks = {c["chunk_id"]: c for c in r["chunks"]}
        for doc in r["retrieved_docs"] + r["response"]["sources"]:
            for key, value in chunks[doc["chunk_id"]].items():
                self.assertEqual(doc[key], value)
            self.assertEqual(doc["original_segment_ids"], r["chunk_to_segment_ids"][doc["chunk_id"]])
        self.assertTrue(r["response"]["sources"])

    def test_captured_asr_and_actual_overlap_are_preserved(self):
        r = self.report
        for segment in r["original_segments"]:
            original = r["raw_asr"][int(segment["segment_id"].split("-")[1])]
            self.assertEqual(segment["text"], original["text"])
            self.assertEqual(segment["start_time"], original["start"])
            self.assertEqual(segment["end_time"], original["end"])
            overlaps = [(max(0, min(segment["end_time"], p["end_time"]) - max(segment["start_time"], p["start_time"])), p)
                        for p in r["diarization"]]
            overlap, matched = max(overlaps, key=lambda pair: pair[0])
            self.assertEqual(segment["speaker_id"], matched["speaker_id"] if overlap else "Unknown")
            self.assertIsNone(segment["confidence"])

    def test_review_quotes_and_final_citation_mapping(self):
        review = json.loads((Path(__file__).resolve().parents[2] / "docs/real_answer_claim_review.json").read_text(encoding="utf-8"))
        source = next(s for s in self.report["response"]["sources"] if s["citation"] == review["citation"])
        self.assertEqual(source["chunk_id"], review["chunk_id"])
        original = {s["segment_id"]: s for s in self.report["original_segments"]}
        for claim in review["claims"]:
            self.assertIn(claim["support_quote"], source["content"])
            self.assertTrue(claim["semantic_support"])
            self.assertTrue(all(s in original for s in claim["original_segment_ids"]))
