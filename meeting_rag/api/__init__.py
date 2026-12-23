"""Focused FastAPI route and schema modules for ConferenceAssistant."""

from .actions import register_action_routes
from .decisions import register_decision_routes
from .exports import register_export_routes
from .meetings import register_meeting_routes
from .observability import install_observability
from .provenance import _public_result, locate_text_source
from .schemas import (
    ActionCreateRequest,
    ActionUpdateRequest,
    AgentAskRequest,
    MeetingMetaRequest,
    MeetingRenameRequest,
    MinutesEditRequest,
    MinutesItemEdit,
    QAHistoryItem,
)

__all__ = [
    "ActionCreateRequest",
    "ActionUpdateRequest",
    "AgentAskRequest",
    "MeetingMetaRequest",
    "MeetingRenameRequest",
    "MinutesEditRequest",
    "MinutesItemEdit",
    "QAHistoryItem",
    "_public_result",
    "install_observability",
    "locate_text_source",
    "register_action_routes",
    "register_decision_routes",
    "register_export_routes",
    "register_meeting_routes",
]
