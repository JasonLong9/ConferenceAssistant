"""Meeting minutes export endpoints (.docx and .pdf)."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Callable
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import Response


def register_export_routes(
    app: FastAPI,
    service: Any,
    *,
    store_or_503: Callable[[], Any],
    result_file: Callable[[Any], Any],
    display_minutes: Callable[[dict], dict],
) -> None:
    @app.get("/api/process/tasks/{task_id}/export")
    async def export_meeting(
        task_id: str,
        format: str = Query(default="docx"),
        include_transcript: bool = Query(default=False),
    ):
        from ..exporters import export_docx, export_pdf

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
