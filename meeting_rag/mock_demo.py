"""Explicit, offline Agent API demo fixtures.

The demo never loads a model, production index, or user meeting directory.
It preserves ``mock-meeting`` first for automated smoke compatibility while
providing Chinese cross-meeting sample records for interactive exploration.
"""
from .agent_api import create_agent_app

_DEMO_MEETINGS = [
    ("mock-meeting", "Mock Planning Meeting"),
    ("demo-harbor-1", "示例会议 · 星港数据中心一期评审（4月2日）"),
    ("demo-harbor-2", "示例会议 · 星港数据中心二期评审（4月9日）"),
]
_DEMO_NAMES = dict(_DEMO_MEETINGS)
_DEMO_DOCS = {
    "mock-meeting": {
        "chunk_id": "mock-chunk-001", "meeting_id": "mock-meeting",
        "meeting_name": "Mock Planning Meeting", "source_type": "transcript",
        "speaker_id": "Speaker_1", "start_time": 0.0, "end_time": 11.0,
        "content": "The mock team will review the agenda on Friday.",
    },
    "demo-harbor-1": {
        "chunk_id": "demo-h1-001", "meeting_id": "demo-harbor-1",
        "meeting_name": _DEMO_NAMES["demo-harbor-1"], "source_type": "transcript",
        "speaker_id": "Speaker_1", "start_time": 12.0, "end_time": 34.0,
        "content": "本次正式决定：星港主节点上线日期为5月15日，设备采购预算上限120万元；由周明轩负责验收方案。",
    },
    "demo-harbor-2": {
        "chunk_id": "demo-h2-001", "meeting_id": "demo-harbor-2",
        "meeting_name": _DEMO_NAMES["demo-harbor-2"], "source_type": "transcript",
        "speaker_id": "Speaker_2", "start_time": 18.0, "end_time": 42.0,
        "content": "鉴于施工延期，正式决定将星港主节点上线日期由5月15日调整为5月22日，预算上限调整为135万元。",
    },
}


class _Cursor:
    def __init__(self, rows): self.rows = rows
    def fetchone(self): return self.rows[0] if self.rows else None
    def fetchall(self): return self.rows


class _DB:
    def execute(self, sql, params=()):
        if "SELECT meeting_id, meeting_name" in sql:
            return _Cursor(list(_DEMO_MEETINGS))
        if "SELECT meeting_name" in sql:
            mid = params[0] if params else ""
            return _Cursor([(_DEMO_NAMES[mid],)] if mid in _DEMO_NAMES else [])
        mid = params[0] if params else ""
        return _Cursor([(1,)] if mid in _DEMO_NAMES else [])


class _Service:
    def __init__(self): self.db = _DB()

    def list_meetings(self, *, limit=50, cursor=None, query=None):
        rows = [
            {"meeting_id": mid, "meeting_name": name, "status": "ready", "updated_at": "2026-04-09 10:00:00"}
            for mid, name in _DEMO_MEETINGS
            if not query or query.casefold() in name.casefold() or query.casefold() in mid.casefold()
        ]
        return {"meetings": rows[:limit], "next_cursor": None}


class _Graph:
    def __init__(self, documents=None, allowed_meeting_ids=None):
        self.documents = documents or _DEMO_DOCS
        self.scope = allowed_meeting_ids

    def invoke(self, state, config=None):
        q = state["question"].lower()
        if "error" in q:
            raise RuntimeError("mock service failure")
        if "unknown" in q or "insufficient" in q or "不能" in q or "身份证" in q:
            return {
                **state, "status": "abstained", "failure_reason": "insufficient_evidence",
                "evidence_reason": "mock evidence is insufficient", "retrieval_results": [],
                "trace": [{"node": "retrieve", "action": "mock", "top_k": 3}],
            }
        mid = state.get("meeting_id")
        if mid in ("demo-harbor-1", "demo-harbor-2"):
            doc = self.documents[mid]
            ans = doc["content"] + f' [{doc["chunk_id"]}]'
            return {
                **state, "status": "answered", "answer": ans, "retrieval_results": [doc],
                "citation_checks": [{"claim": ans, "resolved_chunk_id": doc["chunk_id"], "id_valid": True, "semantic_support": True}],
                "trace": [{"node": "retrieve", "action": "mock", "top_k": 3}, {"node": "citation_check", "action": "mock", "sufficient": True}],
            }
        if not mid and (self.scope is None or {"demo-harbor-1", "demo-harbor-2"} <= self.scope) and any(w in state["question"] for w in ("星港", "预算", "上线", "变更", "冲突")):
            docs = [self.documents["demo-harbor-1"], self.documents["demo-harbor-2"]]
            ans = "一期（4月2日）决定上线日期5月15日、预算120万元 [demo-h1-001]；二期（4月9日）已正式调整为5月22日、135万元 [demo-h2-001]。"
            return {
                **state, "status": "answered", "answer": ans, "retrieval_results": docs,
                "citation_checks": [
                    {"claim": "一期决定5月15日、120万元。", "resolved_chunk_id": "demo-h1-001", "id_valid": True, "semantic_support": True},
                    {"claim": "二期调整为5月22日、135万元。", "resolved_chunk_id": "demo-h2-001", "id_valid": True, "semantic_support": True},
                ],
                "trace": [{"node": "retrieve", "action": "mock_cross", "top_k": 3}, {"node": "citation_check", "action": "mock", "sufficient": True}],
            }
        if self.scope is not None:
            docs = [doc for key, doc in self.documents.items() if key in self.scope]
            if not docs:
                return {**state, "status": "abstained", "failure_reason": "insufficient_evidence", "retrieval_results": []}
            return {**state, "status": "answered",
                    "answer": "\n".join(f'{d["content"]} [{d["chunk_id"]}]' for d in docs),
                    "retrieval_results": docs,
                    "citation_checks": [{"claim": d["content"], "resolved_chunk_id": d["chunk_id"],
                                         "id_valid": True, "semantic_support": True} for d in docs]}
        doc = self.documents["mock-meeting"]
        return {
            **state, "status": "answered", "answer": doc["content"] + f' [{doc["chunk_id"]}]', "retrieval_results": [doc],
            "citation_checks": [{"claim": doc["content"], "resolved_chunk_id": doc["chunk_id"], "id_valid": True, "semantic_support": True}],
            "trace": [{"node": "retrieve", "action": "mock", "top_k": 3}, {"node": "generate", "action": "mock"}, {"node": "citation_check", "action": "mock", "sufficient": True}],
        }


def create_mock_app(*, processing_store=None, frontend_dir=None):
    documents = {mid: doc.copy() for mid, doc in _DEMO_DOCS.items()}
    if processing_store is not None:
        from .processing import MaterialProcessor, run_worker
        for mid, doc in documents.items():
            existing = processing_store.list_tasks(mid, status="succeeded", limit=1)["tasks"]
            if not existing:
                processing_store.submit_file(mid, "sample.txt", doc["content"].encode("utf-8"),
                                             idempotency_key="demo-sample-" + mid)
                run_worker(processing_store, MaterialProcessor(processing_store), once=True)
                existing = processing_store.list_tasks(mid, status="succeeded", limit=1)["tasks"]
            if existing:
                doc.update(source_type="text", start_time=None, end_time=None, speaker_id=None,
                           task_id=existing[0]["task_id"], line_start=1, line_end=1)
    app = create_agent_app(_Service(), object(), graph_factory=lambda *a, **k: _Graph(documents, k.get("allowed_meeting_ids")), processing_store=processing_store,
                           frontend_dir=frontend_dir)
    app.state.demo_mode = True
    return app
