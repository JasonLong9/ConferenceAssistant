"""Compare fixed and adaptive RAG on the same two public production recordings."""
import argparse
import json
import os
import secrets
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("live_report", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = json.loads(args.live_report.read_text(encoding="utf-8"))
    ids = [row["meeting_id"] for row in report["meetings"]]
    if len(ids) != 2 or any(not mid.startswith("P2公开评测-") for mid in ids):
        raise ValueError("use the public P2 live evaluation report")
    args.output.mkdir(parents=True, exist_ok=False)
    load_dotenv(ROOT / ".env")
    from meeting_rag.agent_api import create_agent_app
    from meeting_rag.processing import TaskStore
    from meeting_rag.qa_history import QAHistoryStore
    from meeting_rag.real_agent import ChatClient, open_production_service
    from meeting_rag.reranker import OnnxReranker
    from meeting_rag.workspace_meta import WorkspaceMetaStore
    reranker = OnnxReranker(os.environ["CONFERENCE_RERANKER_MODEL"], threads=int(os.getenv("CONFERENCE_RERANKER_THREADS", "4")))
    dsn = os.environ["CONFERENCE_MYSQL_DSN"]
    service = open_production_service(".rag-milvus", retrieval="adaptive", reranker=reranker,
        milvus_uri=os.environ["CONFERENCE_MILVUS_URI"], milvus_namespace=os.environ["CONFERENCE_MILVUS_NAMESPACE"],
        milvus_token=os.getenv("CONFERENCE_MILVUS_TOKEN"), mysql_dsn=dsn)
    model = ChatClient()
    tasks = TaskStore(".conferenceassistant/processing.sqlite3", ".conferenceassistant/storage", mysql_dsn=dsn)
    token = secrets.token_urlsafe(32)
    app = create_agent_app(service, model, processing_store=tasks, access_tokens={token: ids},
        qa_history=QAHistoryStore(args.output / "history.sqlite3"), workspace_meta=WorkspaceMetaStore(args.output / "meta.sqlite3"))
    results = {"model": model.model, "results": []}
    # Avoid lifespan startup so this comparison never claims production index jobs.
    api = TestClient(app)
    try:
        for mode in ("hybrid", "rerank", "adaptive"):
            service.retrieval = mode
            for index in (0, 1, 3):
                question = report["questions"][index]["question"]
                before = model.usage_snapshot()
                started = time.perf_counter()
                response = api.post("/api/agent/ask", json={"question": question, "meeting_ids": ids},
                                    headers={"Authorization": "Bearer " + token})
                response.raise_for_status()
                after = model.usage_snapshot()
                answer = response.json()
                row = {"mode": mode, "question_index": index, "seconds": round(time.perf_counter() - started, 3),
                       "answer": answer, "usage": {key: after[key] - before[key] for key in before}}
                results["results"].append(row)
                (args.output / "comparison.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
                print(mode, index, answer["status"], row["seconds"], flush=True)
    finally:
        api.close()
        service.close()


if __name__ == "__main__":
    main()
