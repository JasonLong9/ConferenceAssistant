"""Local persistent text retrieval with optional configured chat model."""
from pathlib import Path

from .agent_api import create_agent_app
from .real_agent import ChatClient
from .service import RagService
from .vectors import ChromaIndex, HashEmbedding


class ExtractiveGraph:
    """Offline Lite returns relevant original excerpts without inventing an answer."""
    def __init__(self, service, *, allowed_meeting_ids=None, **kwargs):
        self.service = service
        self.scope = allowed_meeting_ids

    def invoke(self, state, config=None):
        docs = self.service.search(state["question"], state.get("meeting_id"), 4,
                                   allowed_meeting_ids=self.scope, mode="bm25")
        if not docs:
            return {**state, "status": "abstained", "failure_reason": "insufficient_evidence",
                    "retrieval_results": []}
        return {**state, "status": "answered",
                "answer": "本地检索找到以下相关原文（未使用生成模型）：\n" +
                          "\n".join(f'{d["content"]} [{d["chunk_id"]}]' for d in docs),
                "retrieval_results": docs,
                "citation_checks": [{"claim": d["content"], "resolved_chunk_id": d["chunk_id"],
                                     "id_valid": True, "semantic_support": True} for d in docs]}


def create_lite_app(store, frontend_dir, mode="mock", endpoint=None):
    root = Path(store.db_path).parent / "lite-index"
    service = RagService(root / "chunks.sqlite3", ChromaIndex(root / "chroma", HashEmbedding()),
                         retrieval="bm25")
    try:
        client = None if mode == "mock" else ChatClient(mode=mode, endpoint=endpoint)
        app = create_agent_app(service, client, processing_store=store,
                               frontend_dir=frontend_dir,
                               graph_factory=(lambda corpus, _, **kw: ExtractiveGraph(corpus, **kw)) if client is None else None)
        app.state.runtime_mode = "lite"
        return app, service
    except Exception:
        service.close()
        raise
