"""Reproducible demo using existing output minutes; no invented transcript."""

import argparse
import json
from pathlib import Path

from meeting_rag.importers import load_meeting
from meeting_rag.service import RagService
from meeting_rag.vectors import ChromaIndex, HashEmbedding, OnnxBGEEmbedding
from meeting_rag.__main__ import answer_with_model


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--embedding", choices=["hash", "bge-onnx"], default="bge-onnx")
    parser.add_argument("--data-dir", default=".rag-data")
    parser.add_argument("--report", default="docs/stage_one_demo.json")
    parser.add_argument("--llm", action="store_true", help="use the configured chat model")
    args = parser.parse_args()
    embedding = OnnxBGEEmbedding() if args.embedding == "bge-onnx" else HashEmbedding()
    root = Path(__file__).resolve().parents[1]
    service = RagService(Path(args.data_dir) / "chunks.sqlite3",
                         ChromaIndex(Path(args.data_dir) / "chroma", embedding))
    report = dict(embedding=embedding.identity, source="existing output minutes",
                  limitations=["minutes contain possible transcription/summary errors",
                               "no original timed speech text in current example JSON",
                               "no retrieval quality evaluation or semantic citation review"])
    try:
        counts = {}
        for meeting_id, name, filename in [
            ("meeting-134939", "硒元素与健康中国研讨会", "会议纪要_20250711_134939.md"),
            ("meeting-154238", "第二届西文化节集影天西高层论坛", "会议纪要_20250711_154238.md"),
        ]:
            chunks = load_meeting(meeting_id, name, minutes_path=root / "output" / filename)
            counts[meeting_id] = service.ingest_chunks(chunks)
            service.ingest_chunks(chunks)
            assert service.db.execute("SELECT COUNT(*) FROM chunks WHERE meeting_id=?", (meeting_id,)).fetchone()[0] == len(chunks)
        question = "结论与行动项中，科学补硒推广、法规完善、健康政策落实分别要求做什么？"
        answer = service.answer(question, "meeting-134939", top_k=3,
                                generator=answer_with_model if args.llm else None)
        assert answer["sources"] and all(s["meeting_id"] == "meeting-134939" for s in answer["sources"])
        global_results = service.search("科学补硒", top_k=6)
        assert {r["meeting_id"] for r in global_results} == set(counts)
        report.update(chunks_per_meeting=counts, question=question, response=answer,
                      live_llm_called=args.llm,
                      global_meeting_ids=sorted({r["meeting_id"] for r in global_results}),
                      duplicate_ingest_check="passed", meeting_filter_check="passed")
        path = Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(dict(chunks_per_meeting=counts, report=str(path),
                              embedding=embedding.identity, checks="passed")))
    finally:
        service.close()


if __name__ == "__main__":
    main()
