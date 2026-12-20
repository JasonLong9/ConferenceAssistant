"""Shared parameterized list queries and additive SQLite index migrations."""
from __future__ import annotations

import base64
import json
import math


MEETING_INDEXES = (
    "CREATE INDEX IF NOT EXISTS meetings_visible_page ON meetings "
    "(updated_at DESC, meeting_id DESC) WHERE ready_version IS NOT NULL",
)
TASK_INDEXES = (
    "CREATE INDEX IF NOT EXISTS tasks_meeting_page ON processing_tasks "
    "(meeting_id, created_at DESC, task_id DESC)",
    "CREATE INDEX IF NOT EXISTS tasks_meeting_status_page ON processing_tasks "
    "(meeting_id, status, created_at DESC, task_id DESC)",
)
TASK_STATES = {"queued", "running", "succeeded", "failed"}
TASK_COLUMNS = "task_id, meeting_id, status, stage, progress, created_at, updated_at"
TASK_STATUS_SQL = "SELECT * FROM processing_tasks WHERE task_id=?"


def _limit(limit):
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")


def encode_cursor(scope, position):
    raw = json.dumps([1, scope, position], ensure_ascii=False, allow_nan=False).encode()
    return base64.urlsafe_b64encode(raw).decode()


def _decode_cursor(cursor, scope, *, numeric):
    try:
        if not isinstance(cursor, str) or len(cursor) > 4096:
            raise ValueError()
        value = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(value, list) or len(value) != 3 or value[:2] != [1, scope]:
            raise ValueError()
        position = value[2]
        if not isinstance(position, list) or len(position) != 2:
            raise ValueError()
        stamp, identifier = position
        if not isinstance(identifier, str) or not identifier:
            raise ValueError()
        if numeric:
            if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
                raise ValueError()
        elif not isinstance(stamp, str) or not stamp:
            raise ValueError()
        return stamp, identifier
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("invalid cursor or cursor does not match query scope") from None


def _escape_like(value):
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def meeting_page_query(limit=50, cursor=None, *, mysql=False, query=None):
    _limit(limit)
    search = (query or "").strip()
    scope = ["meetings", search] if search else ["meetings"]
    predicate = "visible=1" if mysql else "ready_version IS NOT NULL"
    sql = "SELECT meeting_id, meeting_name, status, updated_at FROM meetings WHERE " + predicate
    params = []
    if search:
        pattern = f"%{_escape_like(search.casefold())}%"
        sql += " AND (LOWER(meeting_name) LIKE ? ESCAPE '\\\\' OR LOWER(meeting_id) LIKE ? ESCAPE '\\\\')" if mysql else (
            " AND (LOWER(meeting_name) LIKE ? ESCAPE '\\' OR LOWER(meeting_id) LIKE ? ESCAPE '\\')"
        )
        params.extend((pattern, pattern))
    if cursor is not None:
        stamp, meeting_id = _decode_cursor(cursor, scope, numeric=False)
        if mysql:
            from datetime import datetime
            try:
                stamp = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S.%f")
            except ValueError:
                raise ValueError("invalid meeting cursor timestamp") from None
            sql += " AND (updated_at < ? OR (updated_at = ? AND meeting_id < ?))"
            params.extend((stamp, stamp, meeting_id))
        else:
            sql += " AND (updated_at, meeting_id) < (?, ?)"
            params.extend((stamp, meeting_id))
    return sql + " ORDER BY updated_at DESC, meeting_id DESC LIMIT ?", tuple(params + [limit + 1]), scope


def task_page_query(meeting_id, status=None, limit=50, cursor=None):
    _limit(limit)
    if not isinstance(meeting_id, str) or not meeting_id.strip():
        raise ValueError("meeting_id must be nonempty")
    if status is not None and status not in TASK_STATES:
        raise ValueError("invalid task status")
    scope = ["tasks", meeting_id, status]
    sql = f"SELECT {TASK_COLUMNS} FROM processing_tasks WHERE meeting_id=?"
    params = [meeting_id]
    if status is not None:
        sql += " AND status=?"
        params.append(status)
    if cursor is not None:
        params.extend(_decode_cursor(cursor, scope, numeric=True))
        sql += " AND (created_at, task_id) < (?, ?)"
    return sql + " ORDER BY created_at DESC, task_id DESC LIMIT ?", tuple(params + [limit + 1]), scope


def page_result(rows, limit, scope, *, items_key, time_key, id_key):
    items = [dict(row) for row in rows[:limit]]
    cursor = None
    if len(rows) > limit:
        last = items[-1]
        cursor = encode_cursor(scope, [last[time_key], last[id_key]])
    return {items_key: items, "next_cursor": cursor}
