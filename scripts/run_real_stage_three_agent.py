"""Run the compiled LangGraph against the existing production RAG directory.

This command requires a configured chat provider. It never falls back to a mock adapter.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from meeting_rag.real_agent import DeepSeekJSON, build_real_graph, open_production_service


def main() -> int:
    parser = argparse.ArgumentParser(description="Real stage-three LangGraph smoke call")
    parser.add_argument("question")
    parser.add_argument("--meeting-id")
    parser.add_argument("--data-dir", default=".rag-real")
    parser.add_argument("--embedding", choices=("bge-onnx",), default="bge-onnx")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--model")
    args = parser.parse_args()

    from dotenv import load_dotenv
    load_dotenv(Path(".env"))
    client = DeepSeekJSON(model=args.model)
    service = open_production_service(args.data_dir, args.embedding)
    try:
        graph = build_real_graph(service, client, initial_top_k=args.top_k)
        state = graph.invoke({
            "question": args.question,
            "meeting_id": args.meeting_id,
            "top_k": args.top_k,
            "retry_count": 0,
            "max_retries": 2,
            "status": "running",
            "trace": [],
        }, config={"recursion_limit": 40})
        aliases = {f"S{i}": d["chunk_id"] for i, d in enumerate(state.get("retrieval_results", []), 1)}
        cited = {aliases.get(c, c) for c in state.get("citations", [])}
        output = {
            "status": state.get("status"),
            "answer": state.get("answer", ""),
            "citations": state.get("citations", []),
            "sources": [
                {k: d.get(k) for k in (
                    "chunk_id", "meeting_id", "source_type", "speaker_id", "start_time", "end_time"
                )}
                for d in state.get("retrieval_results", [])
                if d.get("chunk_id") in cited
            ],
            "retrieved_chunk_ids": [d["chunk_id"] for d in state.get("retrieval_results", [])],
            "retry_count": state.get("retry_count", 0),
            "failure_reason": state.get("failure_reason"),
            "evidence_reason": state.get("evidence_reason"),
            "citation_checks": state.get("citation_checks", []),
            "trace": state.get("trace", []),
        }
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0 if state.get("status") in ("answered", "abstained") else 1
    finally:
        service.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, FileNotFoundError) as exc:
        print(json.dumps({"status": "blocked", "failure_reason": str(exc)}, ensure_ascii=True))
        raise SystemExit(2)
