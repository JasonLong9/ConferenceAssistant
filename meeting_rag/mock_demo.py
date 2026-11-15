"""Explicit, offline Agent API demo fixtures.

The demo never loads a model, production index, or meeting directory.
"""
from types import SimpleNamespace
from .agent_api import create_agent_app

class _Cursor:
    def __init__(self, rows): self.rows = rows
    def fetchone(self): return self.rows[0] if self.rows else None
    def fetchall(self): return self.rows

class _DB:
    def execute(self, sql, params=()):
        if "SELECT meeting_id, meeting_name" in sql:
            return _Cursor([("mock-meeting", "Mock Planning Meeting")])
        if "SELECT meeting_name" in sql:
            return _Cursor([("Mock Planning Meeting",)] if params and params[0] == "mock-meeting" else [])
        return _Cursor([(1,)] if params and params[0] == "mock-meeting" else [])

class _Service:
    def __init__(self): self.db = _DB()

class _Graph:
    def invoke(self, state, config=None):
        q = state["question"].lower()
        if "error" in q:
            raise RuntimeError("mock service failure")
        if "unknown" in q or "insufficient" in q or "不能" in q:
            return {**state, "status":"abstained", "failure_reason":"insufficient_evidence", "evidence_reason":"mock evidence is insufficient", "retrieval_results":[], "trace":[{"node":"retrieve","action":"mock","top_k":3}]}
        doc = {"chunk_id":"mock-chunk-001","meeting_id":"mock-meeting","meeting_name":"Mock Planning Meeting","source_type":"transcript","speaker_id":"Speaker_1","start_time":0.0,"end_time":11.0,"content":"The mock team will review the agenda on Friday."}
        return {**state, "status":"answered", "answer":"The mock team will review the agenda on Friday.", "retrieval_results":[doc], "citation_checks":[{"claim":"The mock team will review the agenda on Friday.","resolved_chunk_id":"mock-chunk-001","id_valid":True,"semantic_support":True}], "trace":[{"node":"retrieve","action":"mock","top_k":3},{"node":"generate","action":"mock"},{"node":"citation_check","action":"mock","sufficient":True}]}

def create_mock_app(*, processing_store=None):
    app = create_agent_app(_Service(), object(), graph_factory=lambda *a, **k: _Graph(), processing_store=processing_store)
    app.state.demo_mode = True
    return app

