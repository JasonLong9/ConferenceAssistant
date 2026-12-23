"""Optional FastAPI surface for the compiled stage-three Agent graph.

The legacy ``/meeting/ask`` endpoint is intentionally untouched.  This module
can be mounted by an existing application or run as a small standalone app.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import Counter
from contextlib import asynccontextmanager
from functools import lru_cache, partial
import mimetypes
import uuid
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Dict, Optional

from urllib.parse import quote
from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Header, Query, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse, RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from .processing import AUDIO, INDEX_LEASE, RECORDING_PART_MAX_BYTES, LeaseLost, TaskStore, keep_lease
from .service import RagService
from .chunks import build_chunks, digest
from .media import PermanentProcessingError

logger = logging.getLogger(__name__)
SSE_AUTH_INTERVAL = 5.0


class QAHistoryItem(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(default="", max_length=4000)


class AgentAskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    meeting_id: Optional[str] = Field(default=None, min_length=1, max_length=200)
    meeting_ids: Optional[list[str]] = Field(default=None, min_length=1, max_length=8)
    task_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    history: list[QAHistoryItem] = Field(default_factory=list, max_length=6)


class MeetingRenameRequest(BaseModel):
    meeting_name: str = Field(min_length=1, max_length=200)


class MeetingMetaRequest(BaseModel):
    archived: Optional[bool] = None
    starred: Optional[bool] = None
    tags: Optional[list[str]] = Field(default=None, max_length=12)


class MinutesItemEdit(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    segments: list[int] = Field(default_factory=list, max_length=64)


class MinutesEditRequest(BaseModel):
    minutes: Dict[str, list[MinutesItemEdit]]


class ActionCreateRequest(BaseModel):
    meeting_id: str = Field(default="", max_length=200)
    title: str = Field(min_length=1, max_length=500)
    owner: str = Field(default="", max_length=120)
    due_date: str = Field(default="", max_length=32)
    status: str = Field(default="pending", max_length=16)
    related_item_id: Optional[str] = Field(default=None, max_length=64)


class ActionUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=500)
    owner: Optional[str] = Field(default=None, max_length=120)
    due_date: Optional[str] = Field(default=None, max_length=32)
    status: Optional[str] = Field(default=None, max_length=16)
    related_item_id: Optional[str] = Field(default=None, max_length=64)
    progress_note: Optional[str] = Field(default=None, max_length=1000)
    unlink: bool = False


def locate_text_source(segments, content):
    """Locate uniquely matching indexed text in the original version's line ranges."""
    rows = [row for row in segments if row.get("line_start") is not None and row.get("text")]
    if not rows or not content:
        return None
    joined = "\n".join(row["text"] for row in rows)
    first = joined.find(content)
    if first < 0 or joined.find(content, first + 1) >= 0:
        return None
    last, offset, matching = first + len(content), 0, []
    for row in rows:
        end = offset + len(row["text"])
        if offset < last and end > first:
            matching.append(row)
        offset = end + 1
    return (matching[0]["line_start"], matching[-1].get("line_end", matching[-1]["line_start"])) if matching else None


def _public_result(state: Dict[str, Any]) -> Dict[str, Any]:
    docs = {d.get("chunk_id"): d for d in state.get("retrieval_results", [])}
    checks = state.get("citation_checks", [])
    cited_ids = []
    for check in checks:
        cid = check.get("resolved_chunk_id")
        if cid and cid in docs and cid not in cited_ids and check.get("id_valid") and check.get("semantic_support") is not False:
            cited_ids.append(cid)
    sources = []
    for cid in cited_ids:
        d = docs[cid]
        sources.append({
            "chunk_id": cid, "meeting_id": d.get("meeting_id"),
            "meeting_name": d.get("meeting_name"), "source_type": d.get("source_type"),
            "speaker_id": d.get("speaker_id"), "start_time": d.get("start_time"),
            "end_time": d.get("end_time"), "content": d.get("content"),
        })
        sources[-1].update({key: d[key] for key in ("audio_task_id", "task_id", "line_start", "line_end")
                            if d.get(key) is not None})
    claims = []
    for check in checks:
        if check.get("claim") and check.get("resolved_chunk_id"):
            claims.append({"text": check["claim"], "citation_chunk_id": check["resolved_chunk_id"],
                           "id_valid": check.get("id_valid"), "semantic_support": check.get("semantic_support")})
    reason = state.get("failure_reason")
    if reason in ("retrieval_error", "generation_error") or str(reason or "").startswith("evidence_checker_error"):
        status = "error"
    elif state.get("status") == "answered":
        status = "answered"
    else:
        status = "abstained"
    # Candidate text and citations are public only after the graph reached a
    # validated answered state.  Retrieval IDs remain useful for diagnostics,
    # but failed candidates must never be presented as an answer.
    final_answered = status == "answered" and not reason
    if not final_answered:
        cited_ids, claims, sources = [], [], []
    return {"status": status, "answer": state.get("answer", "") if final_answered else "",
            "failure_reason": reason, "evidence_reason": state.get("evidence_reason"),
            "citations": cited_ids, "claims": claims, "sources": sources,
            "retrieved_chunk_ids": [d.get("chunk_id") for d in state.get("retrieval_results", [])],
            "retry_count": state.get("retry_count", 0),
            "trace": [{"node": x.get("node"), "action": x.get("action"), "top_k": x.get("top_k"),
                       "retrieval_mode": x.get("retrieval_mode"),
                       "sufficient": x.get("sufficient")} for x in state.get("trace", [])]}


def create_agent_app(service: Any, client: Any, *, graph_factory: Optional[Callable[..., Any]] = None,
                     processing_store: Optional[TaskStore] = None, access_tokens=None,
                     frontend_dir=None, auth=None, qa_history=None, workspace_meta=None) -> FastAPI:
    """Create an app using already initialized production resources.

    ``service`` and ``client`` are injected so tests never load indexes or call
    a real model.  The production caller should initialize them once at startup.
    """
    from .real_agent import build_real_graph
    factory = graph_factory or build_real_graph
    index_stop = asyncio.Event()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if _app.state.processing_store is not None and hasattr(service, "ingest_chunks"):
            index_stop.clear()
            _app.state.index_loop = asyncio.create_task(index_pending_loop())
        try:
            yield
        finally:
            task = _app.state.index_loop
            if task:
                index_stop.set()
                await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(title="ConferenceAssistant Agent API", version="stage-three-b", lifespan=lifespan)
    app.state.demo_mode = False
    app.state.processing_store = processing_store
    if qa_history is None and processing_store is not None:
        from .qa_history import QAHistoryStore
        db_path = getattr(processing_store, "db_path", None)
        mysql_dsn = getattr(processing_store, "mysql_dsn", None)
        if isinstance(mysql_dsn, str) or isinstance(db_path, (str, Path)):
            qa_history = QAHistoryStore(
                Path(db_path).parent / "qa_history.sqlite3" if isinstance(db_path, (str, Path)) else "qa_history.sqlite3",
                mysql_dsn=mysql_dsn if isinstance(mysql_dsn, str) else None,
            )
    app.state.qa_history = qa_history
    if workspace_meta is None and processing_store is not None:
        from .workspace_meta import WorkspaceMetaStore
        db_path = getattr(processing_store, "db_path", None)
        mysql_dsn = getattr(processing_store, "mysql_dsn", None)
        if isinstance(mysql_dsn, str) or isinstance(db_path, (str, Path)):
            workspace_meta = WorkspaceMetaStore(
                Path(db_path).parent / "workspace_meta.sqlite3" if isinstance(db_path, (str, Path)) else "workspace_meta.sqlite3",
                mysql_dsn=mysql_dsn if isinstance(mysql_dsn, str) else None,
            )
    app.state.workspace_meta = workspace_meta
    app.state.index_loop = None
    minutes_locks = [Lock() for _ in range(32)]
    if frontend_dir is not None:
        mimetypes.init()
        mimetypes.add_type("text/javascript", ".js")
        app.mount("/app", StaticFiles(directory=frontend_dir, html=True), name="frontend")

    if auth is not None:
        from .auth_api import install_auth
        install_auth(app, auth)
    elif access_tokens is not None:
        from hmac import compare_digest
        from starlette.responses import JSONResponse

        @app.middleware("http")
        async def authorize(request: Request, call_next):
            if request.method in {"GET", "HEAD"} and (request.url.path == "/api/agent"
                                               or request.url.path.startswith("/app/")):
                return await call_next(request)
            scheme, _, supplied = request.headers.get("Authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not supplied:
                return JSONResponse({"detail": "credentials required"}, status_code=401,
                                    headers={"WWW-Authenticate": "Bearer"})
            for token, scope in access_tokens.items():
                if compare_digest(supplied.encode(), token.encode()):
                    if scope is not None and (request.method, request.url.path) != ("POST", "/api/agent/ask"):
                        return JSONResponse({"detail": "meeting token only permits questions"}, status_code=403)
                    request.state.allowed_meetings = scope
                    return await call_next(request)
            return JSONResponse({"detail": "invalid credentials"}, status_code=401,
                                headers={"WWW-Authenticate": "Bearer"})

    @app.middleware("http")
    async def observe_requests(request: Request, call_next):
        from .observability import record_http, start_span
        started = time.perf_counter()
        traceparent = request.headers.get("traceparent")
        status_code = 500
        with start_span("http.request", {"http.method": request.method, "http.route": request.url.path}, traceparent) as trace_id:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Trace-Id"] = trace_id
        record_http(request.method, request.url.path, status_code, time.perf_counter() - started)
        return response

    @app.get("/metrics")
    async def prometheus_metrics():
        from .observability import METRICS, collect_runtime_gauges
        extra = await asyncio.to_thread(collect_runtime_gauges, service, processing_store)
        body = METRICS.render_prometheus(extra)
        return Response(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")

    def make_graph(scope_label, **kwargs):
        if graph_factory is None and processing_store is not None:
            kwargs["context_retriever"] = related_note_sources
            kwargs["boundary_expander"] = expand_boundary_chunks
        return factory(service, client, scope_label=scope_label, **kwargs)

    @lru_cache(maxsize=64)
    def graph_for(scope_label):
        return make_graph(scope_label)

    @app.get("/api/agent", response_class=HTMLResponse)
    async def agent_page():
        if frontend_dir is not None:
            return RedirectResponse("/app/")
        if auth is not None or access_tokens is not None:
            return HTMLResponse("Build the frontend to use the browser client.", status_code=503)
        return HTMLResponse(_PAGE)

    @app.get("/api/agent/meetings")
    def agent_meetings():
        try:
            rows = service.db.execute(
                "SELECT meeting_id, meeting_name FROM meetings "
                "WHERE ready_version IS NOT NULL ORDER BY meeting_id"
            ).fetchall()
            return {"meetings": [{"meeting_id": row[0], "meeting_name": row[1]} for row in rows]}
        except Exception:
            raise HTTPException(status_code=503, detail="meeting metadata unavailable")

    @app.get("/api/agent/mode")
    async def agent_mode():
        return {"mock": bool(app.state.demo_mode)}

    @app.get("/api/agent/metrics")
    async def agent_metrics():
        snapshot = getattr(client, "usage_snapshot", None)
        usage = snapshot() if callable(snapshot) else None
        return {"model": getattr(client, "model", None) if isinstance(usage, dict) else None,
                "scope": "api_process_since_start",
                "usage": usage if isinstance(usage, dict) else None}

    def current_user(http: Request) -> str:
        user = getattr(http.state, "username", None)
        if user:
            return user
        return "token" if getattr(http.state, "allowed_meetings", None) is not None else "anonymous"

    def resolve_scope(http, meeting_id=None, meeting_ids=None, task_id=None):
        allowed = getattr(http.state, "allowed_meetings", None)
        targets = tuple(sorted(set(meeting_ids or [])))
        if targets and (meeting_id or task_id):
            raise HTTPException(status_code=422, detail="select either one meeting or multiple meetings")
        if len(targets) > 8 or any(not value.strip() or len(value) > 200 or value != value.strip()
                                   for value in targets):
            raise HTTPException(status_code=422, detail="invalid meeting selection")
        if allowed is not None and ((meeting_id and meeting_id not in allowed) or
                                    any(target not in allowed for target in targets)):
            raise HTTPException(status_code=404, detail="meeting not found")
        return targets, ("@multi:" + digest(targets) if targets else (meeting_id or ""))

    @app.get("/api/agent/meetings/tags")
    async def list_meeting_tags():
        if app.state.workspace_meta is None:
            return {"tags": []}
        return {"tags": await asyncio.to_thread(app.state.workspace_meta.all_tags)}

    @app.get("/api/agent/meetings/page")
    async def meeting_page(limit: int = Query(default=50, ge=1, le=100),
                           cursor: Optional[str] = Query(default=None, max_length=4096),
                           q: Optional[str] = Query(default=None, max_length=200),
                           archived: Optional[bool] = Query(default=None),
                           starred: Optional[bool] = Query(default=None),
                           tag: Optional[str] = Query(default=None, max_length=40),
                           date_from: Optional[str] = Query(default=None, max_length=16),
                           date_to: Optional[str] = Query(default=None, max_length=16)):
        if not hasattr(service, "list_meetings"):
            raise HTTPException(status_code=503, detail="meeting pagination unavailable in this mode")
        for label, value in (("date_from", date_from), ("date_to", date_to)):
            if value:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                    raise HTTPException(status_code=422, detail=f"{label} must be YYYY-MM-DD")
                try:
                    from datetime import datetime
                    datetime.strptime(value, "%Y-%m-%d")
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail=f"{label} is not a valid calendar date") from exc
        if date_from and date_to and date_from > date_to:
            raise HTTPException(status_code=422, detail="date_from must not be after date_to")
        has_filters = any(v is not None and v != "" for v in (archived, starred, tag, date_from, date_to))
        try:
            if has_filters:
                # The metadata store can be a separate SQLite database. Walk
                # ordered source pages in bounded batches until the requested
                # result page is full, keeping the cursor at the last match.
                from .sql_queries import _decode_cursor, encode_cursor, page_result
                search = (q or "").strip()
                tag_key = (tag or "").strip().casefold()
                scope = ["filtered-meetings", search, archived, starred, tag_key, date_from, date_to]
                base_scope = ["meetings", search] if search else ["meetings"]
                next_cur = (encode_cursor(base_scope, list(_decode_cursor(cursor, scope, numeric=False)))
                            if cursor is not None else None)
                filtered = []
                while True:
                    page = await asyncio.to_thread(
                        service.list_meetings, limit=100, cursor=next_cur,
                        **({"query": search} if search else {}),
                    )
                    items = page.get("meetings") or []
                    meta_map = (
                        await asyncio.to_thread(
                            app.state.workspace_meta.get_meta_map, [item["meeting_id"] for item in items]
                        )
                        if app.state.workspace_meta is not None else {}
                    )
                    for item in items:
                        meta = meta_map.get(item["meeting_id"], {"archived": False, "starred": False, "tags": []})
                        enriched = {**item, "archived": meta["archived"], "starred": meta["starred"], "tags": meta["tags"]}
                        if archived is not None and enriched["archived"] is not archived:
                            continue
                        if starred is not None and enriched["starred"] is not starred:
                            continue
                        if tag_key and not any(t.casefold() == tag_key for t in enriched["tags"]):
                            continue
                        day = str(enriched.get("updated_at") or "")[:10]
                        if date_from and day and day < date_from:
                            continue
                        if date_to and day and day > date_to:
                            continue
                        filtered.append(enriched)
                        if len(filtered) > limit:
                            return page_result(filtered, limit, scope, items_key="meetings",
                                               time_key="updated_at", id_key="meeting_id")
                    next_cur = page.get("next_cursor")
                    if not next_cur:
                        return {"meetings": filtered, "next_cursor": None}

            if q is not None and q.strip():
                result = await asyncio.to_thread(service.list_meetings, limit=limit, cursor=cursor, query=q.strip())
            else:
                result = await asyncio.to_thread(service.list_meetings, limit=limit, cursor=cursor)
            items = result.get("meetings") or []
            if app.state.workspace_meta is not None and items:
                meta_map = await asyncio.to_thread(
                    app.state.workspace_meta.get_meta_map, [item["meeting_id"] for item in items]
                )
                result = {
                    **result,
                    "meetings": [
                        {
                            **item,
                            "archived": meta_map.get(item["meeting_id"], {}).get("archived", False),
                            "starred": meta_map.get(item["meeting_id"], {}).get("starred", False),
                            "tags": meta_map.get(item["meeting_id"], {}).get("tags", []),
                        }
                        for item in items
                    ],
                }
            return result
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except Exception:
            raise HTTPException(status_code=503, detail="meeting metadata unavailable")

    @app.patch("/api/agent/meetings/{meeting_id}/meta")
    async def update_meeting_meta(meeting_id: str, body: MeetingMetaRequest):
        if app.state.workspace_meta is None:
            raise HTTPException(status_code=503, detail="meeting metadata store unavailable")
        row = await asyncio.to_thread(
            lambda: service.db.execute("SELECT 1 FROM meetings WHERE meeting_id=?", (meeting_id,)).fetchone()
        )
        if row is None:
            raise HTTPException(status_code=404, detail="meeting not found")
        return await asyncio.to_thread(
            app.state.workspace_meta.update_meta,
            meeting_id,
            archived=body.archived,
            starred=body.starred,
            tags=body.tags,
        )

    @app.patch("/api/agent/meetings/{meeting_id}")
    async def rename_meeting(meeting_id: str, body: MeetingRenameRequest):
        if not hasattr(service, "rename_meeting"):
            raise HTTPException(status_code=503, detail="meeting rename unavailable in this mode")
        try:
            return await asyncio.to_thread(service.rename_meeting, meeting_id, body.meeting_name)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except KeyError:
            raise HTTPException(status_code=404, detail="meeting not found")
        except Exception:
            raise HTTPException(status_code=503, detail="meeting rename failed")

    @app.delete("/api/agent/meetings/{meeting_id}", status_code=204)
    async def delete_meeting(meeting_id: str):
        if not hasattr(service, "delete_meeting"):
            raise HTTPException(status_code=503, detail="meeting delete unavailable in this mode")
        try:
            deleted = await asyncio.to_thread(service.delete_meeting, meeting_id)
        except Exception:
            raise HTTPException(status_code=503, detail="meeting delete failed")
        if deleted is False:
            raise HTTPException(status_code=404, detail="meeting not found")
        if app.state.qa_history is not None:
            try:
                await asyncio.to_thread(app.state.qa_history.delete_meeting, meeting_id)
            except Exception as exc:
                logger.warning("Failed to clear QA history for deleted meeting (%s)", type(exc).__name__)
        if app.state.workspace_meta is not None:
            try:
                await asyncio.to_thread(app.state.workspace_meta.delete_meeting_data, meeting_id)
            except Exception as exc:
                logger.warning("Failed to clear meeting metadata (%s)", type(exc).__name__)

    def meta_or_503():
        if app.state.workspace_meta is None:
            raise HTTPException(status_code=503, detail="action center store unavailable")
        return app.state.workspace_meta

    @app.get("/api/actions")
    async def list_actions(
        status: Optional[str] = Query(default=None),
        owner: Optional[str] = Query(default=None, max_length=120),
        meeting_id: Optional[str] = Query(default=None, max_length=200),
        q: Optional[str] = Query(default=None, max_length=200),
        limit: int = Query(default=200, ge=1, le=500),
    ):
        try:
            items = await asyncio.to_thread(
                meta_or_503().list_actions,
                status=status, owner=owner, meeting_id=meeting_id, query=q, limit=limit,
            )
            return {"items": items}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/api/actions")
    async def create_action(body: ActionCreateRequest, http: Request):
        try:
            return await asyncio.to_thread(
                meta_or_503().create_action,
                body.meeting_id, body.title,
                owner=body.owner, due_date=body.due_date, status=body.status, related_item_id=body.related_item_id,
                actor=current_user(http),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/api/actions/import/{task_id}")
    async def import_actions_from_task(task_id: str, http: Request):
        store = store_or_503()
        task = await asyncio.to_thread(store.get_task, task_id)
        if not task or task["status"] != "succeeded":
            raise HTTPException(status_code=404, detail="meeting not ready")
        path = result_file(task)
        if path is None:
            raise HTTPException(status_code=404, detail="result unavailable")
        payload = display_minutes(json.loads(path.read_text(encoding="utf-8")))
        todos = (payload.get("minutes") or {}).get("待办") or []
        return await asyncio.to_thread(
            meta_or_503().import_from_minutes, payload.get("meeting_id") or task["meeting_id"], todos, task_id, current_user(http)
        )

    @app.get("/api/actions/summary")
    async def action_summary(today: Optional[str] = Query(default=None, max_length=10)):
        from datetime import date
        try:
            return await asyncio.to_thread(meta_or_503().action_summary, today or date.today().isoformat())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/actions/{item_id}/progress")
    async def action_progress(item_id: str):
        result = await asyncio.to_thread(meta_or_503().action_progress, item_id)
        if result is None:
            raise HTTPException(status_code=404, detail="action item not found")
        return result

    @app.patch("/api/actions/{item_id}")
    async def update_action(item_id: str, body: ActionUpdateRequest, http: Request):
        try:
            updated = await asyncio.to_thread(
                meta_or_503().update_action,
                item_id, title=body.title, owner=body.owner, due_date=body.due_date, status=body.status,
                related_item_id=body.related_item_id, progress_note=body.progress_note, unlink=body.unlink, actor=current_user(http),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        if updated is None:
            raise HTTPException(status_code=404, detail="action item not found")
        return updated

    @app.delete("/api/actions/{item_id}", status_code=204)
    async def delete_action(item_id: str):
        deleted = await asyncio.to_thread(meta_or_503().delete_action, item_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="action item not found")

    @app.get("/api/agent/history")
    async def get_history(http: Request,
                          meeting_id: Optional[str] = Query(default=None, max_length=200),
                          meeting_ids: Optional[list[str]] = Query(default=None),
                          task_id: Optional[str] = Query(default=None, max_length=64),
                          limit: int = Query(default=50, ge=1, le=100)):
        if app.state.qa_history is None:
            return {"turns": []}
        scope = getattr(http.state, "allowed_meetings", None)
        _, target = resolve_scope(http, meeting_id, meeting_ids, task_id)
        turns = await asyncio.to_thread(app.state.qa_history.list_turns, current_user(http), target, limit=limit, task_id=task_id)
        if scope is not None:
            turns = [turn for turn in turns if all(s.get("meeting_id") in scope for s in turn["sources"])
                     and all(mid in scope for mid in (turn.get("meeting_ids") or []))]
        return {"turns": turns}

    @app.delete("/api/agent/history", status_code=204)
    async def clear_history(http: Request, meeting_id: Optional[str] = Query(default=None, max_length=200),
                            meeting_ids: Optional[list[str]] = Query(default=None),
                            task_id: Optional[str] = Query(default=None, max_length=64)):
        if app.state.qa_history is None:
            return
        _, target = resolve_scope(http, meeting_id, meeting_ids, task_id)
        if meeting_id is None and not meeting_ids:
            target = None
        await asyncio.to_thread(app.state.qa_history.delete_turns, current_user(http), target, task_id=task_id)

    @app.delete("/api/agent/history/{turn_id}", status_code=204)
    async def delete_history_turn(turn_id: str, http: Request):
        if app.state.qa_history is None:
            raise HTTPException(status_code=404, detail="history item not found")
        deleted = await asyncio.to_thread(app.state.qa_history.delete_turn, current_user(http), turn_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="history item not found")

    @app.post("/api/agent/ask")
    async def agent_ask(request: AgentAskRequest, http: Request):
        question = request.question.strip()
        if not question:
            raise HTTPException(status_code=422, detail="question must not be blank")
        scope = getattr(http.state, "allowed_meetings", None)
        targets, history_key = resolve_scope(http, request.meeting_id, request.meeting_ids, request.task_id)
        selected = None
        if request.task_id:
            if not request.meeting_id or processing_store is None:
                raise HTTPException(status_code=422, detail="select a meeting with its version")
            task = await asyncio.to_thread(processing_store.get_task, request.task_id)
            path = result_file(task)
            if path is None or task["meeting_id"] != request.meeting_id:
                raise HTTPException(status_code=404, detail="meeting version not found")
            selected = (task, path)
        if auth is not None:
            from .auth_api import TASK_STREAM_PERMISSIONS
            can_open_audio = TASK_STREAM_PERMISSIONS <= getattr(http.state, "permissions", set())
        else:
            can_open_audio = scope is None
        history_payload = [item.model_dump() for item in request.history]
        username = current_user(http)

        def invoke():
            effective_question = question
            if history_payload and graph_factory is None and client is not None:
                from .real_agent import contextualize_question
                effective_question = contextualize_question(client, question, history_payload)
            label = None
            if targets:
                names = {}
                for mid in targets:
                    row = service.db.execute("SELECT meeting_name FROM meetings WHERE meeting_id=?", (mid,)).fetchone()
                    if row is None:
                        raise HTTPException(status_code=404, detail="meeting not found")
                    names[mid] = row['meeting_name'] if isinstance(row, dict) else row[0]
                label = "所选会议（逐场核对，引用各自原文）：" + "；".join(f"{mid} / {name}" for mid, name in names.items())
                from .minutes import cross_overview_section
                section = cross_overview_section(effective_question)
                if section and processing_store is not None:
                    combined = {"status": "answered", "retrieval_results": [], "citation_checks": [],
                                "evidence_reason": "meeting_minutes", "trace": [{"node": "overview", "retrieval_mode": "meeting_minutes"}]}
                    answers = []
                    for mid, name in names.items():
                        overview = summarize_meeting(mid, section, can_open_audio)
                        if overview is None:
                            answers.append(f"{name}\n暂无可核对的{section}记录。")
                            continue
                        answers.append(f"{name}\n{overview['answer']}")
                        combined["retrieval_results"].extend(dict(source, meeting_name=name) for source in overview["retrieval_results"])
                        combined["citation_checks"].extend(overview["citation_checks"])
                    if combined["citation_checks"]:
                        combined["answer"] = "\n\n".join(answers)
                        return combined, effective_question
            if request.meeting_id:
                try:
                    row = service.db.execute("SELECT meeting_name FROM meetings WHERE meeting_id=?",
                                             (request.meeting_id,)).fetchone()
                except Exception as exc:
                    raise HTTPException(status_code=503, detail="meeting metadata unavailable") from exc
                if row is None:
                    raise HTTPException(status_code=404, detail="meeting not found")
                name = row["meeting_name"] if isinstance(row, dict) else row[0]
                label = f"meeting_id={request.meeting_id}; meeting_name={name}"
                from .minutes import overview_section
                section = overview_section(effective_question)
                if section:
                    overview = summarize_meeting(request.meeting_id, section, can_open_audio, selected)
                    if overview is not None:
                        return overview, effective_question
            if selected:
                from .version_search import VersionSearch
                task, path = selected
                payload = json.loads(path.read_text(encoding="utf-8"))
                audio_task = task["task_id"] if can_open_audio and audio_file(processing_store, task) else None
                corpus = VersionSearch(task["meeting_id"], name, task["task_id"],
                                       payload["segments"], audio_task, service)
                graph = factory(corpus, client, scope_label=label + "; selected meeting version")
            elif targets:
                graph = make_graph(label, allowed_meeting_ids=frozenset(targets), selected_meeting_ids=targets)
            else:
                graph = (graph_for(label) if scope is None else
                         make_graph(label, allowed_meeting_ids=scope))
            state = graph.invoke({"question": effective_question, "meeting_id": request.meeting_id,
                                  "retry_count": 0, "status": "running", "trace": []}, {"recursion_limit": 40})
            if targets and any(doc.get("meeting_id") not in targets for doc in state.get("retrieval_results", [])):
                raise RuntimeError("cross-meeting retrieval violated selection")
            if not selected and state.get("status") == "answered" and can_open_audio and processing_store is not None:
                attach_audio_sources(state)
            return state, effective_question

        try:
            state, effective_question = await asyncio.to_thread(invoke)
            payload = _public_result(state)
            if request.task_id:
                payload["task_id"] = request.task_id
            if targets:
                payload["meeting_ids"] = list(targets)
            if effective_question != question:
                payload["effective_question"] = effective_question
            if app.state.qa_history is not None and payload["status"] in {"answered", "abstained"}:
                try:
                    saved = await asyncio.to_thread(
                        app.state.qa_history.save_turn, username, history_key, question, payload
                    )
                    payload["turn_id"] = saved["turn_id"]
                    payload["created_at"] = saved["created_at"]
                except Exception as exc:
                    logger.warning("Failed to persist QA history (%s)", type(exc).__name__)
            return payload
        except HTTPException:
            raise
        except (TimeoutError, OSError) as exc:
            logger.warning("agent service unavailable: %s", type(exc).__name__)
            raise HTTPException(status_code=503, detail="agent service unavailable")
        except Exception as exc:
            logger.warning("agent request failed: %s", type(exc).__name__)
            raise HTTPException(status_code=500, detail="agent request failed")

    def store_or_503() -> TaskStore:
        if app.state.processing_store is None:
            raise HTTPException(status_code=503, detail="processing service is not configured")
        return app.state.processing_store

    def result_file(task):
        if not task or task["status"] != "succeeded" or not task.get("result_path"):
            return None
        path = Path(task["result_path"]).resolve()
        return path if path.parent == (processing_store.storage_dir / "results").resolve() and path.is_file() else None

    def display_minutes(payload):
        if (payload.get("minutes_coverage") or {}).get("edited") and "source_minutes" not in payload:
            # Earlier versions saved unchecked user-supplied references.
            for rows in (payload.get("minutes") or {}).values():
                for row in rows:
                    row.update(segments=[], manual=True)
            payload["summary_sources"] = []
        payload.pop("source_minutes", None)
        return payload

    def latest_result(meeting_id):
        if processing_store is None:
            return None, None
        listing = processing_store.list_tasks(meeting_id, status="succeeded", limit=5)
        for item in listing["tasks"]:
            task_id = item["task_id"]
            if processing_store.task_progress(task_id)[1] != "ready":
                continue
            task = processing_store.get_task(task_id)
            path = result_file(task)
            if path:
                return task, path
        return None, None

    def _add_neighbors(source, sources, meeting_id, *, max_total=None):
        """Include adjacent transcript chunks when speech continues across a boundary."""
        content = (source.get("content") or "").strip()
        version = source.get("source_version")
        index = source.get("chunk_index")
        if source.get("source_type") != "transcript" or not isinstance(index, int) or version is None:
            return
        adjacent = []
        # Transcript chunks are cut on time/length limits, which can split a phrase
        # or department name across consecutive chunks (e.g. "市场" | "部").
        if content and content[0] not in "。！？；":
            adjacent.append(index - 1)
        if content and content[-1] not in "。！？；":
            adjacent.append(index + 1)
        for neighbor in adjacent:
            if neighbor < 0 or (max_total is not None and len(sources) >= max_total):
                continue
            extra = service.db.execute("""SELECT c.* FROM chunks c JOIN meetings m
                ON m.meeting_id=c.meeting_id AND m.ready_version=c.snapshot
                WHERE c.meeting_id=? AND c.source_type='transcript'
                  AND c.source_version=? AND c.chunk_index=? LIMIT 1""",
                (meeting_id, version, neighbor)).fetchall()
            for row in extra:
                doc = dict(row)
                sources.setdefault(doc["chunk_id"], doc)

    def expand_boundary_chunks(docs, meeting_id, *, max_extra=6):
        """Attach adjacent continuations, prioritizing chunks broken mid-phrase or mid-number."""
        sources = {doc["chunk_id"]: doc for doc in docs}
        cap = len(sources) + max_extra
        incomplete_tail = re.compile(r"(?:[0-9]|或|或者|和|与|及|满|送|买|从|由|将|把|到|在|是|为|有|说|这|那|个)$")
        incomplete_head = re.compile(r"^(?:[0-9]|送|买|部|局|处|组|员|会|元|万|年|月|日|天|毛|块|折|桶|层|的|了|和|与|及)")
        candidates = []
        try:
            for source in list(docs):
                content = (source.get("content") or "").strip()
                version = source.get("source_version")
                index = source.get("chunk_index")
                if source.get("source_type") != "transcript" or not isinstance(index, int) or version is None or not content:
                    continue
                if content[-1] not in "。！？；":
                    priority = 0 if incomplete_tail.search(content) else 1
                    candidates.append((priority, 0, version, index + 1))
                if content[0] not in "。！？；" and index > 0:
                    priority = 0 if incomplete_head.search(content) else 2
                    candidates.append((priority, 1, version, index - 1))
            seen_req = set()
            candidates.sort(key=lambda item: (item[0], item[1]))
            for _, _, version, neighbor in candidates:
                if len(sources) >= cap:
                    break
                key = (version, neighbor)
                if key in seen_req:
                    continue
                seen_req.add(key)
                extra = service.db.execute("""SELECT c.* FROM chunks c JOIN meetings m
                    ON m.meeting_id=c.meeting_id AND m.ready_version=c.snapshot
                    WHERE c.meeting_id=? AND c.source_type='transcript'
                      AND c.source_version=? AND c.chunk_index=? LIMIT 1""",
                    (meeting_id, version, neighbor)).fetchall()
                for row in extra:
                    doc = dict(row)
                    sources.setdefault(doc["chunk_id"], doc)
        except Exception as exc:
            logger.warning("Boundary chunk expansion unavailable (%s)", type(exc).__name__)
        return list(sources.values())

    def related_note_sources(question, meeting_id):
        """Use matching minutes as a locator for actual indexed transcript passages."""
        def grams(text):
            cleaned = re.sub(r"[^\w]", "", text.casefold())
            return {cleaned[i:i+2] for i in range(len(cleaned) - 1)}

        try:
            _, path = latest_result(meeting_id)
            if path is None:
                return []
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("summary_kind") != "ai":
                return []
            stop = {"会议", "原文", "什么", "最后", "根据", "请引", "引用", "对应", "问题",
                    "哪些", "分别", "怎么", "如何", "是否", "可以", "需要", "之后", "这边",
                    "一个", "这个", "那个", "还是", "进行", "开展", "以及", "并且", "相关"}
            wanted = grams(question) - stop
            notes = payload.get("source_minutes") if (payload.get("minutes_coverage") or {}).get("edited") else payload.get("minutes")
            notes = notes or {}
            from .real_agent import comparison_question
            compare = comparison_question(question)
            # Score every decision/action note, preferring distinct items rather than
            # letting duplicate wordings over the same segment consume every slot.
            matched = []
            for name in ("决定", "待办"):
                for row in notes.get(name, []):
                    overlap = grams(row["text"]) & wanted
                    if not row.get("manual") and (len(overlap) >= 2 or (compare and name == "决定")):
                        matched.append((name, row, overlap))
            frequency = Counter(term for _, _, overlap in matched for term in overlap)
            ranked = [(sum(1 / frequency[term] for term in overlap), len(overlap),
                       1 if name == "决定" else 0, row) for name, row, overlap in matched]
            # A department name may appear in most tasks. A rarer matching topic
            # term should distinguish the relevant task from those shared names.
            ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
            selected, seen_spans = [], []
            for _, overlap, _, row in ranked:
                if overlap < 3 and len(selected) >= (4 if compare else 2):
                    continue
                refs = set(row.get("segments") or [])
                if not refs:
                    continue
                # Avoid letting near-identical duplicate notes crowd out other relevant topics.
                if any(len(refs & prev) / max(1, len(refs | prev)) >= 0.8 for prev in seen_spans):
                    continue
                selected.append(row)
                seen_spans.append(refs)
                if len(selected) >= 4:
                    break
            points = []
            for row in selected:
                refs = [i for i in row["segments"] if type(i) is int and 0 <= i < len(payload["segments"])]
                if not refs:
                    continue
                # A long assignment may cite the subject, central detail and final
                # instruction in distinct chunks. Preserve the middle reference too.
                for i in dict.fromkeys((refs[0], refs[len(refs) // 2], refs[-1])):
                    start = payload["segments"][i].get("start")
                    if start is not None and start not in points:
                        points.append(start)
            sources = {}
            for point in points:
                if len(sources) >= 12:
                    break
                rows = service.db.execute("""SELECT c.* FROM chunks c JOIN meetings m
                    ON m.meeting_id=c.meeting_id AND m.ready_version=c.snapshot
                    WHERE c.meeting_id=? AND c.source_type='transcript' AND c.start_time<=? AND c.end_time>=?
                    ORDER BY c.chunk_index LIMIT 2""", (meeting_id, point, point)).fetchall()
                for row in rows:
                    source = dict(row)
                    sources[source["chunk_id"]] = source
            for source in list(sources.values()):
                if len(sources) >= 12:
                    break
                _add_neighbors(source, sources, meeting_id, max_total=12)
            return list(sources.values())[:12]
        except Exception as exc:
            logger.warning("Additional transcript lookup unavailable (%s)", type(exc).__name__)
            return []

    @lru_cache(maxsize=12)
    def recover_overview(path, modified):
        from .minutes import summarize
        payload = json.loads(path.read_text(encoding="utf-8"))
        # Read-only for users with question permission only.
        notes = summarize(client, payload.get("segments", []))
        if not notes:
            raise ValueError("overview unavailable")
        return notes

    def summarize_meeting(meeting_id, section, can_open_audio, selected=None):
        from .minutes import overview_answer
        task, path = selected or latest_result(meeting_id)
        if path is None:
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if (payload.get("minutes_coverage") or {}).get("edited"):
                # Manual additions are visible in the document, never used as
                # transcript evidence. Legacy edits have no trusted snapshot.
                notes = payload.get("source_minutes")
                if not notes or not notes.get(section):
                    with minutes_locks[hash(path) % len(minutes_locks)]:
                        notes = recover_overview(path, path.stat().st_mtime_ns)
            elif payload.get("summary_kind") == "ai":
                notes = payload["minutes"]
                if section in ("决定", "待办") and not notes.get(section):
                    # Older minutes may have omitted this section. Review the complete
                    # authorized transcript once instead of relying on a few search hits.
                    with minutes_locks[hash(path) % len(minutes_locks)]:
                        recovered = recover_overview(path, path.stat().st_mtime_ns)
                    if recovered.get(section):
                        notes = recovered
            else:
                with minutes_locks[hash(path) % len(minutes_locks)]:
                    notes = recover_overview(path, path.stat().st_mtime_ns)
        except (OSError, ValueError, KeyError):
            return None
        audio_task = task["task_id"] if can_open_audio and audio_file(processing_store, task) else None
        return overview_answer(meeting_id, payload["segments"], notes, section, audio_task,
                               task_id=task["task_id"])

    def attach_audio_sources(state):
        checked = {item.get("resolved_chunk_id") for item in state.get("citation_checks", []) if item.get("id_valid")}
        results = {}
        for source in state.get("retrieval_results", []):
            start = source.get("start_time")
            if source.get("chunk_id") not in checked:
                continue
            meeting_id = source["meeting_id"]
            if meeting_id not in results:
                task, path = latest_result(meeting_id)
                matched = None
                if path:
                    try:
                        payload = json.loads(path.read_text(encoding="utf-8"))
                        begins = {(row.get("start"), row["text"].strip()) for row in payload["segments"]}
                        matched = (task["task_id"], begins, payload["segments"], bool(audio_file(processing_store, task)))
                    except (OSError, ValueError, KeyError):
                        pass
                results[meeting_id] = matched
            audio = results[meeting_id]
            if audio and audio[3] and start is not None and source.get("source_type") == "transcript" and (start, source["content"].split("\n", 1)[0].strip()) in audio[1]:
                source["audio_task_id"] = audio[0]
            elif audio and not audio[3] and source.get("source_type") in {"minutes", "text"}:
                lines = locate_text_source(audio[2], source.get("content"))
                if lines:
                    source.update(task_id=audio[0], line_start=lines[0], line_end=lines[1])

    def index_job(job, worker_id):
        store = app.state.processing_store
        task_id = job["task_id"]
        guard = partial(store.index_lease, task_id, worker_id)
        try:
            with keep_lease(partial(store.renew_index, task_id, worker_id), INDEX_LEASE):
                task = store.get_task(task_id)
                payload = json.loads(Path(task["result_path"]).read_text(encoding="utf-8"))
                segments = payload.get("segments", [])
                normalized = [{"start_time": float(x["start"]), "end_time": float(x["end"]),
                               "speaker_id": x.get("speaker_id") or "Unknown", "text": x["text"]}
                              for x in segments if all(k in x for k in ("start", "end", "text"))]
                # Keep a single, timed representation of audio in the index.
                indexed_minutes = "" if normalized else (payload.get("transcript") or payload.get("summary", ""))
                chunks = build_chunks(payload["meeting_id"], payload["meeting_id"], normalized,
                                      minutes=indexed_minutes, max_chars=500, max_pause_seconds=3, max_span_seconds=24)
                if isinstance(service, RagService):
                    service.ingest_chunks(chunks, index_lease=guard)
                else:
                    with guard(complete=True):
                        service.ingest_chunks(chunks)
                        probe = payload.get("transcript", "")[:200] or payload.get("summary", "")[:200]
                        if not service.search(probe, payload["meeting_id"], 1):
                            raise RuntimeError("index verification returned no chunks")
        except LeaseLost:
            logger.info("index attempt lost its lease: %s", task_id)
        except Exception as exc:
            logger.warning("index job failed: %s", type(exc).__name__)
            store.fail_index(task_id, worker_id, f"{type(exc).__name__}: {exc}")

    async def index_pending_loop():
        store = app.state.processing_store
        backoff = 1.0
        while not index_stop.is_set():
            worker_id = "api-indexer-" + str(uuid.uuid4())
            try:
                job = await asyncio.to_thread(store.claim_index, worker_id)
                backoff = 1.0
                if job:
                    await asyncio.to_thread(index_job, job, worker_id)
                    continue
            except Exception:
                logger.exception("index queue unavailable; backing off %.0fs", backoff)
                try:
                    await asyncio.wait_for(index_stop.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(30.0, backoff * 2)
                continue
            try:
                await asyncio.wait_for(index_stop.wait(), timeout=1.5)
            except asyncio.TimeoutError:
                pass

    @app.post("/api/process/recordings")
    def create_recording(meeting_id: str = Form(...)):
        try:
            return store_or_503().create_session(meeting_id.strip())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/api/process/recordings/{session_id}/parts")
    async def upload_recording_part(session_id: str, sequence: int = Form(...), file: UploadFile = File(...)):
        try:
            if file.size is not None and file.size > RECORDING_PART_MAX_BYTES:
                raise HTTPException(status_code=413, detail="recording part exceeds size limit")
            data = await file.read(RECORDING_PART_MAX_BYTES + 1)
            if len(data) > RECORDING_PART_MAX_BYTES:
                raise HTTPException(status_code=413, detail="recording part exceeds size limit")
            return await asyncio.to_thread(store_or_503().save_part, session_id, sequence, data,
                                           Path(file.filename or ".webm").suffix)
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.post("/api/process/recordings/{session_id}/finalize")
    async def finalize_recording(session_id: str, expected_parts: Optional[int] = Form(default=None)):
        try:
            task_id = await asyncio.to_thread(store_or_503().finalize_session, session_id,
                                              expected_parts=expected_parts)
            return {"task_id": task_id, "status": "queued"}
        except (ValueError, KeyError, LeaseLost) as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.post("/api/process/upload")
    async def upload_material(meeting_id: str = Form(...), file: UploadFile = File(...),
                              asr_hotwords: str = Form(default="", max_length=300),
                              idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key")):
        try:
            filename = file.filename or "upload.bin"
            version = "processing-v1"
            if Path(filename).suffix.lower() in AUDIO:
                from .audio_speakers import audio_config_version
                version = audio_config_version()
            options = {"idempotency_key": idempotency_key, "config_version": version}
            if asr_hotwords:
                options["asr_hotwords"] = asr_hotwords
            task_id = await asyncio.to_thread(store_or_503().submit_stream, meeting_id.strip(), filename,
                                              file.file, **options)
            return {"task_id": task_id, "status": "queued"}
        except PermanentProcessingError as exc:
            raise HTTPException(status_code=503, detail="audio recognition configuration unavailable") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/process/tasks")
    async def task_page(meeting_id: Optional[str] = Query(default=None, min_length=1, max_length=200),
                        status: Optional[str] = Query(default=None),
                        limit: int = Query(default=50, ge=1, le=100),
                        cursor: Optional[str] = Query(default=None, max_length=4096)):
        try:
            if meeting_id is None:
                return await asyncio.to_thread(store_or_503().list_recent_tasks, status=status, limit=limit)
            return await asyncio.to_thread(store_or_503().list_tasks, meeting_id,
                                           status=status, limit=limit, cursor=cursor)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/process/tasks/{task_id}")
    async def process_status(task_id: str):
        store = store_or_503()
        task = await asyncio.to_thread(store.get_task, task_id)
        if not task:
            raise HTTPException(status_code=404, detail="task not found")
        task.pop("input_path", None); task.pop("worker_id", None); task.pop("lease_until", None)
        _, task["index_status"] = await asyncio.to_thread(store.task_progress, task_id)
        return task

    def audio_file(store, task):
        path = Path(task["input_path"]).resolve()
        if (path.parent != (store.storage_dir / "inputs").resolve()
                or path.suffix.lower() not in AUDIO or not path.is_file()):
            return None
        return path

    @app.get("/api/process/tasks/{task_id}/audio")
    def process_audio(task_id: str):
        store = store_or_503()
        task = store.get_task(task_id)
        path = audio_file(store, task) if task and task["status"] == "succeeded" else None
        if path is None:
            raise HTTPException(status_code=404, detail="audio unavailable")
        types = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".webm": "audio/webm",
                 ".m4a": "audio/mp4", ".mp4": "video/mp4"}
        return FileResponse(path, media_type=types[path.suffix.lower()],
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @app.get("/api/process/tasks/{task_id}/result")
    async def process_result(task_id: str):
        task = store_or_503().get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="task not found")
        if task["status"] == "failed":
            raise HTTPException(status_code=409, detail=task.get("error") or "processing failed")
        if task["status"] != "succeeded":
            return {"task_id": task_id, "status": task["status"], "progress": task["progress"]}
        payload = display_minutes(json.loads(Path(task["result_path"]).read_text(encoding="utf-8")))
        payload["has_audio"] = audio_file(store_or_503(), task) is not None
        _, index_status = await asyncio.to_thread(store_or_503().task_progress, task_id)
        payload["index_status"] = index_status if index_status in {"ready", "failed"} else "pending"
        return payload

    @app.post("/api/process/tasks/{task_id}/minutes")
    def retry_minutes(task_id: str, regenerate: bool = False):
        from .minutes import generate, format_notes
        store = store_or_503()
        task = store.get_task(task_id)
        if not task or task["status"] != "succeeded":
            raise HTTPException(status_code=404, detail="meeting not ready")
        path = result_file(task)
        if path is None:
            raise HTTPException(status_code=404, detail="result unavailable")
        with minutes_locks[hash(path) % len(minutes_locks)]:
            payload = json.loads(path.read_text(encoding="utf-8"))
            previous = (payload.get("minutes_coverage") or {}).get("incomplete", [])
            if regenerate or payload.get("summary_kind") != "ai" or previous:
                coverage = {}
                try:
                    notes = generate(client, payload["segments"], coverage=coverage,
                                     previous=(payload["minutes"], payload["minutes_coverage"])
                                     if previous and not regenerate and not (payload.get("minutes_coverage") or {}).get("edited") else None)
                except Exception:
                    raise HTTPException(status_code=503, detail="minutes unavailable") from None
                if regenerate and payload.get("summary_kind") == "ai" and coverage["incomplete"]:
                    raise HTTPException(status_code=503, detail="minutes regeneration incomplete")
                if not previous or len(coverage["incomplete"]) <= len(previous):
                    payload.update(format_notes(notes, payload["segments"], "ai", coverage=coverage))
                    payload.pop("source_minutes", None)
                    temp = path.with_suffix(f".{uuid.uuid4()}.tmp")
                    try:
                        temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                        temp.replace(path)
                    finally:
                        temp.unlink(missing_ok=True)
        return {key: payload.get(key) for key in ("summary_kind", "summary", "minutes", "summary_sources", "minutes_coverage")}

    @app.put("/api/process/tasks/{task_id}/minutes")
    def edit_minutes(task_id: str, body: MinutesEditRequest):
        from .minutes import SECTIONS, format_notes
        store = store_or_503()
        task = store.get_task(task_id)
        if not task or task["status"] != "succeeded":
            raise HTTPException(status_code=404, detail="meeting not ready")
        path = result_file(task)
        if path is None:
            raise HTTPException(status_code=404, detail="result unavailable")
        with minutes_locks[hash(path) % len(minutes_locks)]:
            payload = json.loads(path.read_text(encoding="utf-8"))
            max_index = len(payload.get("segments") or [])
            coverage = dict(payload.get("minutes_coverage") or {})
            if not coverage.get("edited") and payload.get("summary_kind") == "ai":
                payload["source_minutes"] = payload.get("minutes", {})
            trusted = payload.get("source_minutes") or {}
            sections: Dict[str, list[dict[str, Any]]] = {}
            for name in SECTIONS:
                rows = []
                for item in body.minutes.get(name, []):
                    text = item.text.strip()
                    if not text:
                        continue
                    original = next((row for row in trusted.get(name, []) if row["text"] == text), None)
                    if original:
                        refs = sorted({i for i in original["segments"] if 0 <= i < max_index})
                        rows.append({"text": text, "segments": refs})
                    else:
                        rows.append({"text": text, "segments": [], "manual": True})
                sections[name] = rows
            payload.update(
                format_notes(
                    sections, payload.get("segments") or [], "ai",
                    coverage={"batches": 0, "incomplete": [], **coverage, "edited": True},
                )
            )
            temp = path.with_suffix(f".{uuid.uuid4()}.tmp")
            try:
                temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
        return {key: payload.get(key) for key in ("summary_kind", "summary", "minutes", "summary_sources", "minutes_coverage")}

    @app.get("/api/process/tasks/{task_id}/export")
    async def export_meeting(
        task_id: str,
        format: str = Query(default="docx"),
        include_transcript: bool = Query(default=False),
    ):
        from .exporters import export_docx, export_pdf
        fmt = format.strip().lower()
        if fmt not in {"docx", "pdf"}:
            raise HTTPException(status_code=422, detail="format must be docx or pdf")
        store = store_or_503()
        task = await asyncio.to_thread(store.get_task, task_id)
        if not task or task["status"] != "succeeded":
            raise HTTPException(status_code=404, detail="meeting not ready")
        path = result_file(task)
        if path is None:
            raise HTTPException(status_code=404, detail="result unavailable")
        payload = display_minutes(json.loads(path.read_text(encoding="utf-8")))
        meeting_id = payload.get("meeting_id") or task["meeting_id"]
        meeting_name = meeting_id
        try:
            row = await asyncio.to_thread(
                lambda: service.db.execute("SELECT meeting_name FROM meetings WHERE meeting_id=?", (meeting_id,)).fetchone()
            )
            if row is not None:
                meeting_name = row["meeting_name"] if isinstance(row, dict) else row[0]
        except Exception:
            pass
        try:
            if fmt == "docx":
                data = await asyncio.to_thread(
                    export_docx, meeting_name, payload,
                    created_at=task.get("created_at"), include_transcript=include_transcript,
                )
                media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            else:
                data = await asyncio.to_thread(
                    export_pdf, meeting_name, payload,
                    created_at=task.get("created_at"), include_transcript=include_transcript,
                )
                media_type = "application/pdf"
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        safe_name = re.sub(r'[\\/:*?"<>|]+', "_", meeting_name).strip() or "meeting"
        encoded = quote(f"{safe_name}.{fmt}")
        return Response(
            content=data,
            media_type=media_type,
            headers={
                "Content-Disposition": f"attachment; filename=\"meeting.{fmt}\"; filename*=UTF-8''{encoded}",
                "Cache-Control": "private, no-store",
            },
        )

    @app.post("/api/process/tasks/{task_id}/index/retry")
    def retry_index(task_id: str):
        store = store_or_503()
        if result_file(store.get_task(task_id)) is None:
            raise HTTPException(status_code=404, detail="meeting not ready")
        status = store.retry_failed_index(task_id)
        if status is None:
            raise HTTPException(status_code=409, detail="index job unavailable")
        return {"task_id": task_id, "index_status": "ready" if status == "succeeded" else status}

    @app.get("/api/process/tasks/{task_id}/events")
    async def process_events(task_id: str, request: Request):
        store = store_or_503()
        if not await asyncio.to_thread(store.get_task, task_id):
            raise HTTPException(status_code=404, detail="task not found")

        async def events():
            previous = None
            token = getattr(request.state, "jwt_token", None)
            next_auth_check = time.monotonic()
            while not await request.is_disconnected():
                if token and time.monotonic() >= next_auth_check:
                    from .auth_api import TASK_STREAM_PERMISSIONS
                    try:
                        identity = await asyncio.to_thread(auth.authenticate, token)
                    except Exception:
                        logger.exception("SSE authorization could not be revalidated")
                        identity = None
                    if identity is None or not TASK_STREAM_PERMISSIONS <= identity[1]:
                        yield 'event: auth-expired\ndata: {"code":"auth_expired"}\n\n'
                        return
                    next_auth_check = time.monotonic() + SSE_AUTH_INTERVAL
                try:
                    task, index_status = await asyncio.to_thread(store.task_progress, task_id)
                except Exception as exc:
                    logger.warning("Task progress temporarily unavailable (%s)", type(exc).__name__)
                    yield ": keepalive\n\n"
                    await asyncio.sleep(1)
                    continue
                if task is None:
                    yield 'event: progress\ndata: {"status":"missing","done":true}\n\n'
                    return
                done = task["status"] == "failed" or (
                    task["status"] == "succeeded" and index_status in {"ready", "failed"}
                )
                state = {key: task[key] for key in ("task_id", "status", "stage", "progress")}
                state.update(index_status=index_status, done=done)
                if state != previous:
                    yield "event: progress\ndata: " + json.dumps(state, ensure_ascii=False) + "\n\n"
                    previous = state
                else:
                    yield ": keepalive\n\n"
                if done:
                    return
                await asyncio.sleep(1)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app


_PAGE = """<!doctype html><meta charset='utf-8'><title>ConferenceAssistant Agent</title>
<style>body{font:16px sans-serif;max-width:900px;margin:2rem auto}textarea{width:100%;height:6rem}button{padding:.6rem 1rem}pre{white-space:pre-wrap;background:#f5f5f5;padding:1rem}.busy{opacity:.6}</style>
<h1>会议 Agent 问答</h1><label>会议<select id='meeting'><option value=''>全部会议</option></select></label>
<section><h2>资料处理</h2><input id='meetingId' placeholder='会议 ID' value='new-meeting'><input id='upload' type='file' accept='.wav,.mp3,.m4a,.mp4,.webm,.txt,.md,.vtt,.srt'><button id='submitUpload'>上传并处理</button><button id='record'>开始录音</button><button id='stop' disabled>停止并处理</button><p id='processState'></p></section>
<p><textarea id='question' placeholder='输入问题'></textarea></p><button id='ask'>提问</button><span id='state'></span><div id='out'></div>
<script>
const q=document.querySelector('#question'),m=document.querySelector('#meeting'),b=document.querySelector('#ask'),s=document.querySelector('#state'),o=document.querySelector('#out');
const meetingId=document.querySelector('#meetingId'),upload=document.querySelector('#upload'),submitUpload=document.querySelector('#submitUpload'),record=document.querySelector('#record'),stop=document.querySelector('#stop'),processState=document.querySelector('#processState'); let recorder,recordingStream,sessionId,sequence=0,pendingUploads=[];
async function pollTask(id){for(;;){const r=await fetch('/api/process/tasks/'+id);const x=await r.json();processState.textContent='任务 '+id+'：'+x.stage+' '+x.progress+'%';if(x.status==='succeeded'||x.status==='failed'){if(x.status==='succeeded')processState.textContent+='；处理完成，可在问答页选择会议';else processState.textContent+='；失败：'+(x.error||'unknown');return}await new Promise(resolve=>setTimeout(resolve,1000))}}
submitUpload.onclick=async()=>{if(!upload.files[0]||!meetingId.value.trim())return;submitUpload.disabled=true;processState.textContent='上传中…';try{const fd=new FormData();fd.append('meeting_id',meetingId.value.trim());fd.append('file',upload.files[0]);const r=await fetch('/api/process/upload',{method:'POST',body:fd});const x=await r.json();if(!r.ok)throw Error(x.detail||'upload failed');pollTask(x.task_id)}catch(e){processState.textContent='失败：'+e.message}finally{submitUpload.disabled=false}};
record.onclick=async()=>{try{if(!meetingId.value.trim())throw Error('请填写会议 ID');if(!window.isSecureContext&&location.hostname!=='localhost'&&location.hostname!=='127.0.0.1')throw Error('浏览器录音需要 HTTPS 安全上下文');if(!navigator.mediaDevices?.getUserMedia)throw Error('当前浏览器不支持麦克风采集');const choices=[['audio/webm;codecs=opus','webm'],['audio/webm','webm'],['audio/mp4','mp4']];const selected=choices.find(x=>MediaRecorder.isTypeSupported(x[0]));if(!selected)throw Error('浏览器没有支持的 WebM 或 MP4 录音格式');record.disabled=true;const r=await fetch('/api/process/recordings',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'meeting_id='+encodeURIComponent(meetingId.value.trim())});const x=await r.json();if(!r.ok)throw Error(x.detail);sessionId=x.session_id;sequence=0;pendingUploads=[];recordingStream=await navigator.mediaDevices.getUserMedia({audio:true});recorder=new MediaRecorder(recordingStream,{mimeType:selected[0]});recorder.ondataavailable=e=>{if(!e.data.size)return;const n=sequence++;const fd=new FormData();fd.append('sequence',String(n));fd.append('file',e.data,'part-'+n+'.'+selected[1]);const uploadPromise=Promise.all(pendingUploads).then(()=>fetch('/api/process/recordings/'+sessionId+'/parts',{method:'POST',body:fd})).then(async r=>{if(!r.ok)throw Error('片段 '+n+' 保存失败；录音不完整，不能提交');processState.textContent='服务端已保存片段 '+n});pendingUploads.push(uploadPromise)};recorder.start(5000);stop.disabled=false;processState.textContent='录音中（仅浏览器麦克风；片段按序保存）'}catch(e){recordingStream?.getTracks().forEach(t=>t.stop());record.disabled=false;let message=e.message;if(e.name==='NotAllowedError')message='麦克风权限被拒绝';else if(e.name==='NotFoundError'||e.name==='DevicesNotFoundError')message='未找到可用麦克风设备';else if(e.name==='NotSupportedError')message='浏览器不支持当前录音格式';processState.textContent='录音失败：'+message}};
stop.onclick=async()=>{stop.disabled=true;const stopped=new Promise(resolve=>recorder.addEventListener('stop',resolve,{once:true}));recorder.stop();recordingStream?.getTracks().forEach(t=>t.stop());try{await stopped;await Promise.all(pendingUploads);const fd=new FormData();fd.append('expected_parts',String(sequence));const r=await fetch('/api/process/recordings/'+sessionId+'/finalize',{method:'POST',body:fd});const x=await r.json();if(!r.ok)throw Error(x.detail||'finalize failed');await pollTask(x.task_id)}catch(e){processState.textContent='结束失败：'+e.message}finally{record.disabled=false}};
fetch('/api/agent/meetings').then(r=>r.ok?r.json():Promise.reject()).then(x=>(x.meetings||[]).forEach(v=>m.append(new Option(v.meeting_name+' ('+v.meeting_id+')',v.meeting_id)))).catch(()=>{});
fetch('/api/agent/mode').then(r=>r.json()).then(x=>{if(x.mock){const p=document.createElement('p');p.textContent='Mock 演示：使用模拟数据，未调用真实模型。普通问题=回答；包含 unknown/insufficient=证据不足拒答；包含 error=服务错误。';p.style.cssText='padding:1rem;background:#fff3cd;border:2px solid #c98b00;font-weight:bold';document.querySelector('h1').after(p)}}).catch(()=>{});
function render(x){o.textContent='';const h=document.createElement('h2');h.textContent=x.status||'error';o.append(h);if(x.answer){const p=document.createElement('p');p.textContent=x.answer;o.append(p)}if(x.failure_reason){const p=document.createElement('p');p.textContent='原因：'+x.failure_reason;o.append(p)}(x.claims||[]).forEach(c=>{const p=document.createElement('p');p.textContent='主张：'+c.text+'；引用：'+(c.citation_chunk_id||'');o.append(p)});(x.sources||[]).forEach(d=>{const z=document.createElement('details'),sum=document.createElement('summary');sum.textContent=d.chunk_id||'来源';z.append(sum);const p=document.createElement('p');p.textContent='会议：'+(d.meeting_name||d.meeting_id||'')+'；时间：'+(d.start_time!=null&&d.end_time!=null?('chunk级时间范围：'+d.start_time+'–'+d.end_time+' 秒'):'无时间信息');z.append(p);const pre=document.createElement('pre');pre.textContent=d.content||'';z.append(pre);o.append(z)})}
b.onclick=async()=>{if(!q.value.trim()||b.disabled)return;b.disabled=true;s.textContent=' 请求中…';o.textContent='';try{const r=await fetch('/api/agent/ask',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q.value,meeting_id:m.value||null})});const x=await r.json();render(r.ok?x:{status:'error',failure_reason:x.detail||'service_error'})}catch(e){render({status:'error',failure_reason:'service_error'})}finally{b.disabled=false;s.textContent=''}};
</script>"""


__all__ = ["AgentAskRequest", "create_agent_app", "_public_result"]
