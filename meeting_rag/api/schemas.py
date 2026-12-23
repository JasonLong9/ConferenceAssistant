"""Pydantic request schemas shared across the Agent API routers."""
from __future__ import annotations

from typing import Dict, Optional

from pydantic import BaseModel, Field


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
