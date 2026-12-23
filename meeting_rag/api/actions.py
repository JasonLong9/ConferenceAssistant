"""Action Center CRUD, cross-meeting linking, progress tracking, and minutes import."""
from __future__ import annotations

import asyncio
import json
from datetime import date
from typing import Callable, Optional

from fastapi import FastAPI, HTTPException, Query, Request

from .schemas import ActionCreateRequest, ActionUpdateRequest


def register_action_routes(
    app: FastAPI,
    *,
    meta_or_503: Callable[[], object],
    store_or_503: Callable[[], object],
    result_file: Callable[[object], object],
    display_minutes: Callable[[dict], dict],
    current_user: Callable[[Request], str],
) -> None:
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
