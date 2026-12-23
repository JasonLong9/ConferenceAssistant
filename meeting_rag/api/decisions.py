"""FastAPI routes for the temporal decision knowledge graph."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Optional

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)
    project_id: Optional[str] = Field(default=None, max_length=64)


class MeetingBindRequest(BaseModel):
    meeting_id: str = Field(min_length=1, max_length=200)
    meeting_date: str = Field(min_length=10, max_length=16)
    sequence_no: int = Field(default=0, ge=0, le=10000)


class DecisionCreateRequest(BaseModel):
    project_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=500)
    meeting_id: str = Field(default="", max_length=200)
    source_task_id: str = Field(default="", max_length=64)
    topic_key: str = Field(default="", max_length=120)
    summary: str = Field(default="", max_length=2000)
    status: str = Field(default="active", max_length=24)
    owner: str = Field(default="", max_length=120)
    decided_at: str = Field(default="", max_length=16)
    source_segments: list[int] = Field(default_factory=list, max_length=64)


class DecisionUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=500)
    summary: Optional[str] = Field(default=None, max_length=2000)
    status: Optional[str] = Field(default=None, max_length=24)
    topic_key: Optional[str] = Field(default=None, max_length=120)
    owner: Optional[str] = Field(default=None, max_length=120)
    decided_at: Optional[str] = Field(default=None, max_length=16)


class DecisionImportRequest(BaseModel):
    project_id: str = Field(min_length=1, max_length=64)
    meeting_date: str = Field(default="", max_length=16)
    sequence_no: int = Field(default=0, ge=0, le=10000)


class RelationCreateRequest(BaseModel):
    from_type: str = Field(default="decision", max_length=24)
    from_id: str = Field(min_length=1, max_length=200)
    relation_type: str = Field(min_length=1, max_length=32)
    to_type: str = Field(default="decision", max_length=24)
    to_id: str = Field(min_length=1, max_length=200)
    reason: str = Field(default="", max_length=1000)
    evidence_meeting_id: str = Field(default="", max_length=200)
    evidence_task_id: str = Field(default="", max_length=64)
    evidence_segments: list[int] = Field(default_factory=list, max_length=64)


class EvolutionAnalyzeRequest(BaseModel):
    apply: bool = False


def register_decision_routes(
    app: FastAPI,
    *,
    client: Any,
    decisions_or_503: Callable[[], Any],
    meta_or_503: Callable[[], Any],
    store_or_503: Callable[[], Any],
    result_file: Callable[[Any], Any],
    display_minutes: Callable[[dict], dict],
) -> None:
    @app.get("/api/decisions/projects")
    async def list_projects():
        return {"projects": await asyncio.to_thread(decisions_or_503().list_projects)}

    @app.post("/api/decisions/projects")
    async def create_project(body: ProjectCreateRequest):
        try:
            return await asyncio.to_thread(
                decisions_or_503().create_project,
                body.name, description=body.description, project_id=body.project_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.delete("/api/decisions/projects/{project_id}", status_code=204)
    async def delete_project(project_id: str):
        deleted = await asyncio.to_thread(decisions_or_503().delete_project, project_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="project not found")

    @app.post("/api/decisions/projects/{project_id}/meetings")
    async def bind_project_meeting(project_id: str, body: MeetingBindRequest):
        try:
            return await asyncio.to_thread(
                decisions_or_503().bind_meeting,
                project_id, body.meeting_id, body.meeting_date, sequence_no=body.sequence_no,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/decisions/projects/{project_id}/meetings")
    async def list_project_meetings(project_id: str):
        return {"meetings": await asyncio.to_thread(decisions_or_503().list_timeline_meetings, project_id)}

    @app.get("/api/decisions")
    async def list_decisions(
        project_id: Optional[str] = Query(default=None, max_length=64),
        status: Optional[str] = Query(default=None, max_length=24),
        meeting_id: Optional[str] = Query(default=None, max_length=200),
    ):
        try:
            store = decisions_or_503()
            items = await asyncio.to_thread(store.list_decisions, project_id=project_id, status=status, meeting_id=meeting_id)
            rels = await asyncio.to_thread(store.list_relations, project_id=project_id)
            return {"decisions": items, "relations": rels}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/decisions/active")
    async def list_active_decisions(project_id: Optional[str] = Query(default=None, max_length=64)):
        return {"decisions": await asyncio.to_thread(decisions_or_503().active_decisions, project_id)}

    @app.post("/api/decisions")
    async def create_decision(body: DecisionCreateRequest):
        try:
            return await asyncio.to_thread(
                decisions_or_503().create_decision,
                body.project_id, body.title,
                meeting_id=body.meeting_id, source_task_id=body.source_task_id,
                topic_key=body.topic_key, summary=body.summary, status=body.status,
                owner=body.owner, decided_at=body.decided_at,
                source_segments=body.source_segments, manual=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/api/decisions/import/{task_id}")
    async def import_decisions_from_task(task_id: str, body: DecisionImportRequest):
        pstore = store_or_503()
        task = await asyncio.to_thread(pstore.get_task, task_id)
        if not task or task["status"] != "succeeded":
            raise HTTPException(status_code=404, detail="meeting not ready")
        path = result_file(task)
        if path is None:
            raise HTTPException(status_code=404, detail="result unavailable")
        payload = display_minutes(json.loads(path.read_text(encoding="utf-8")))
        notes = (payload.get("minutes") or {}).get("决定") or []
        try:
            return await asyncio.to_thread(
                decisions_or_503().import_from_minutes,
                body.project_id,
                payload.get("meeting_id") or task["meeting_id"],
                task_id,
                notes,
                meeting_date=body.meeting_date,
                sequence_no=body.sequence_no,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/api/decisions/relations")
    async def add_decision_relation(body: RelationCreateRequest):
        try:
            return await asyncio.to_thread(
                decisions_or_503().add_relation,
                body.from_type, body.from_id, body.relation_type, body.to_type, body.to_id,
                reason=body.reason, evidence_meeting_id=body.evidence_meeting_id,
                evidence_task_id=body.evidence_task_id, evidence_segments=body.evidence_segments,
                manual=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.delete("/api/decisions/relations/{relation_id}", status_code=204)
    async def delete_decision_relation(relation_id: str):
        deleted = await asyncio.to_thread(decisions_or_503().delete_relation, relation_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="relation not found")

    @app.post("/api/decisions/projects/{project_id}/analyze")
    async def analyze_project_evolution(project_id: str, body: EvolutionAnalyzeRequest):
        if client is None or not hasattr(client, "complete_json"):
            raise HTTPException(status_code=503, detail="LLM client unavailable for evolution analysis")
        try:
            return await asyncio.to_thread(
                decisions_or_503().propose_evolution_relations, client, project_id, apply=body.apply
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/decisions/stalled-actions")
    async def stalled_actions(
        project_id: Optional[str] = Query(default=None, max_length=64),
        min_meetings: int = Query(default=3, ge=2, le=20),
    ):
        try:
            items = await asyncio.to_thread(
                decisions_or_503().stalled_actions, meta_or_503(),
                project_id=project_id, min_meetings=min_meetings,
            )
            return {"items": items}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/decisions/{decision_id}/timeline")
    async def decision_timeline(decision_id: str):
        tl = await asyncio.to_thread(decisions_or_503().decision_timeline, decision_id)
        if tl is None:
            raise HTTPException(status_code=404, detail="decision not found")
        return tl

    @app.patch("/api/decisions/{decision_id}")
    async def update_decision(decision_id: str, body: DecisionUpdateRequest):
        try:
            updated = await asyncio.to_thread(
                decisions_or_503().update_decision,
                decision_id, title=body.title, summary=body.summary, status=body.status,
                topic_key=body.topic_key, owner=body.owner, decided_at=body.decided_at,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        if updated is None:
            raise HTTPException(status_code=404, detail="decision not found")
        return updated

    @app.delete("/api/decisions/{decision_id}", status_code=204)
    async def delete_decision(decision_id: str):
        deleted = await asyncio.to_thread(decisions_or_503().delete_decision, decision_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="decision not found")
