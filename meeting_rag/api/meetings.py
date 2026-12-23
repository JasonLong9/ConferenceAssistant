"""Meeting library, pagination, metadata, rename, and delete endpoints."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query

from .schemas import MeetingMetaRequest, MeetingRenameRequest

logger = logging.getLogger(__name__)


def register_meeting_routes(app: FastAPI, service: Any) -> None:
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
                from ..sql_queries import _decode_cursor, encode_cursor, page_result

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
