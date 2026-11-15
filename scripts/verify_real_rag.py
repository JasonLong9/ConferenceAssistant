"""Trace captured real ASR through builder, SQLite, Chroma and answer sources."""
import argparse
import json
from dataclasses import asdict
from pathlib import Path

from meeting_rag.chunks import build_chunks
from meeting_rag.service import RagService
from meeting_rag.vectors import ChromaIndex, OnnxBGEEmbedding
from meeting_rag.__main__ import deepseek


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="output/rag_real/raw_transcript.json")
    parser.add_argument("--question", required=True)
    parser.add_argument("--llm", action="store_true")
    args = parser.parse_args()
    raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
    segments = sorted(raw["segments"], key=lambda s: (s["start_time"], s["end_time"], s["speaker_id"], s["text"].strip()))
    chunks = build_chunks("real-arbitration-excerpt", "河北人设仲裁需求会：真实音频开头片段", segments,
                          max_chars=300, max_pause_seconds=3)
    lineage, cursor = {}, 0
    for chunk in chunks:
        start = cursor
        text = ""
        while cursor < len(segments):
            text = "\n".join(s["text"].strip() for s in segments[start:cursor+1])
            cursor += 1
            if text == chunk.content:
                break
        group = segments[start:cursor]
        assert text == chunk.content and group
        assert (chunk.start_time, chunk.end_time) == (group[0]["start_time"], group[-1]["end_time"])
        assert all(s["speaker_id"] == chunk.speaker_id for s in group)
        lineage[chunk.chunk_id] = [s["segment_id"] for s in group]
    assert cursor == len(segments)
    service = RagService(".rag-real/chunks.sqlite3", ChromaIndex(".rag-real/chroma", OnnxBGEEmbedding()))
    try:
        service.ingest_chunks(chunks)
        service.ingest_chunks(chunks)
        docs = service.search(args.question, "real-arbitration-excerpt", 5)
        response = service.answer(args.question, "real-arbitration-excerpt", 5,
                                  generator=deepseek if args.llm else None)
        expected = {c.chunk_id: asdict(c) for c in chunks}
        for doc in docs + response["sources"]:
            assert all(doc[k] == v for k, v in expected[doc["chunk_id"]].items())
            doc["original_segment_ids"] = lineage[doc["chunk_id"]]
        count = service.db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        assert count == len(chunks)
        report = dict(input=args.input, audio_sha256=raw["audio_sha256"], clip_sha256=raw["clip_sha256"],
            clip_start_seconds=raw["clip_start_seconds"], clip_duration_seconds=raw["clip_duration_seconds"],
            original_segments=segments, chunks=[asdict(c) for c in chunks], chunk_to_segment_ids=lineage,
            raw_asr=raw["raw_asr"], diarization=raw["diarization"],
            unmatched_segment_ids=raw["unmatched_segment_ids"],
            question=args.question, retrieved_docs=docs, response=response,
            verification=dict(segment_coverage="passed", content_and_time_and_speaker="passed",
                              sqlite_and_vector_metadata="passed", idempotency="passed"),
            legacy_smoke=raw["legacy_smoke"],
            limitations=["only opening excerpt of real meeting, not full recording", "speaker IDs are automatic acoustic clusters, not verified identities",
                         "ASR text is machine output, not manually corrected", "semantic claim review must be recorded separately"])
        path = Path("docs/real_transcript_demo.json")
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(dict(chunks=len(chunks), segments=len(segments), report=str(path))))
    finally:
        service.close()


if __name__ == "__main__":
    main()
