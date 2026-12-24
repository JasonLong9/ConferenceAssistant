"""Additive per-meeting metadata (archive/star/tags) and centralized action items."""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .mysql_tasks import MySQLTaskConnection

SQLITE_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS meeting_meta (
        meeting_id TEXT PRIMARY KEY,
        archived INTEGER NOT NULL DEFAULT 0,
        starred INTEGER NOT NULL DEFAULT 0,
        tags_json TEXT NOT NULL DEFAULT '[]',
        updated_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS action_items (
        item_id TEXT PRIMARY KEY,
        meeting_id TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        owner TEXT NOT NULL DEFAULT '',
        due_date TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        source_segments_json TEXT NOT NULL DEFAULT '[]',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS action_items_status ON action_items (status, due_date, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS action_items_meeting ON action_items (meeting_id, created_at DESC)",
    """CREATE TABLE IF NOT EXISTS action_tracking (
        item_id TEXT PRIMARY KEY, group_id TEXT NOT NULL, source_task_id TEXT NOT NULL DEFAULT ''
    )""",
    "CREATE INDEX IF NOT EXISTS action_tracking_group ON action_tracking(group_id)",
    """CREATE TABLE IF NOT EXISTS action_progress (
        event_id TEXT PRIMARY KEY, item_id TEXT NOT NULL, status TEXT NOT NULL,
        note TEXT NOT NULL, change_kind TEXT NOT NULL, created_at REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS action_progress_item ON action_progress(item_id, created_at)",
    "CREATE TABLE IF NOT EXISTS action_event_context (event_id TEXT PRIMARY KEY, details_json TEXT NOT NULL)",
)

MYSQL_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS meeting_meta (
        meeting_id VARCHAR(200) PRIMARY KEY,
        archived TINYINT(1) NOT NULL DEFAULT 0,
        starred TINYINT(1) NOT NULL DEFAULT 0,
        tags_json TEXT NOT NULL,
        updated_at DOUBLE NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS action_items (
        item_id VARCHAR(64) PRIMARY KEY,
        meeting_id VARCHAR(200) NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        owner VARCHAR(120) NOT NULL DEFAULT '',
        due_date VARCHAR(32) NOT NULL DEFAULT '',
        status VARCHAR(16) NOT NULL DEFAULT 'pending',
        source_segments_json TEXT NOT NULL,
        created_at DOUBLE NOT NULL,
        updated_at DOUBLE NOT NULL,
        INDEX action_items_status (status, due_date, created_at DESC),
        INDEX action_items_meeting (meeting_id, created_at DESC)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS action_tracking (
        item_id VARCHAR(64) PRIMARY KEY, group_id VARCHAR(64) NOT NULL,
        source_task_id VARCHAR(64) NOT NULL DEFAULT '', INDEX action_tracking_group(group_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS action_progress (
        event_id VARCHAR(64) PRIMARY KEY, item_id VARCHAR(64) NOT NULL, status VARCHAR(16) NOT NULL,
        note TEXT NOT NULL, change_kind VARCHAR(32) NOT NULL, created_at DOUBLE NOT NULL,
        INDEX action_progress_item(item_id, created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS action_event_context (
        event_id VARCHAR(64) PRIMARY KEY, details_json TEXT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
)

ACTION_STATES = {"pending", "in_progress", "done"}
ACTION_SELECT = ("SELECT a.*, COALESCE(t.group_id,a.item_id) AS group_id, "
                 "COALESCE(t.source_task_id,'') AS source_task_id "
                 "FROM action_items a LEFT JOIN action_tracking t ON a.item_id=t.item_id")
_OWNER_PREFIX = re.compile(
    r"^(?:请|由)?([\u4e00-\u9fffA-Za-z0-9]{1,12}?(?:委员会|办公室|部门|小组|团队|中心|部|局|处|组|经理|主管))"
)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class _ClosingSQLite(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def _normalize_tags(tags: list[str]) -> list[str]:
    result, seen = [], set()
    for raw in tags:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()[:24]
        if not cleaned or cleaned.casefold() in seen:
            continue
        seen.add(cleaned.casefold())
        result.append(cleaned)
        if len(result) >= 12:
            break
    return result


def _parse_json_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
        return value if isinstance(value, list) else []
    except (TypeError, ValueError):
        return []


def _guess_owner(text: str) -> str:
    match = _OWNER_PREFIX.match((text or "").strip())
    if match:
        return match.group(1)
    match = re.match(r"^(?:请|由)?([\u4e00-\u9fff]{2,4})(?:负责|負責|[：:])", (text or "").strip())
    if match and not re.search(r"会议|會議|全体|全體|各方|各位|相关|相關|有关|有關|小组|小組|部门|部門|后续|後續", match.group(1)):
        return match.group(1)
    return ""


def _validate_due_date(value: Optional[str]) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if not _DATE_RE.fullmatch(cleaned):
        raise ValueError("due_date must be YYYY-MM-DD or empty")
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("due_date is not a valid calendar date") from exc
    return cleaned


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class WorkspaceMetaStore:
    """Stores meeting archive/star/tags and centralized action items."""

    def __init__(self, db_path: str | Path, *, mysql_dsn: Optional[str] = None):
        self.db_path = Path(db_path)
        self.mysql_dsn = mysql_dsn
        if not mysql_dsn:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            for sql in MYSQL_SCHEMA if mysql_dsn else SQLITE_SCHEMA:
                db.execute(sql)

    def _connect(self):
        if self.mysql_dsn:
            return MySQLTaskConnection(self.mysql_dsn)
        conn = sqlite3.connect(str(self.db_path), timeout=30, factory=_ClosingSQLite)
        conn.row_factory = sqlite3.Row
        return conn

    def get_meta(self, meeting_id: str) -> dict[str, Any]:
        return self.get_meta_map([meeting_id]).get(
            meeting_id, {"meeting_id": meeting_id, "archived": False, "starred": False, "tags": []}
        )

    def get_meta_map(self, meeting_ids: list[str]) -> dict[str, dict[str, Any]]:
        ids = [mid for mid in dict.fromkeys(meeting_ids) if mid]
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with self._connect() as db:
            rows = db.execute(
                f"SELECT meeting_id, archived, starred, tags_json FROM meeting_meta WHERE meeting_id IN ({placeholders})",
                tuple(ids),
            ).fetchall()
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            result[row["meeting_id"]] = {
                "meeting_id": row["meeting_id"],
                "archived": bool(row["archived"]),
                "starred": bool(row["starred"]),
                "tags": [str(t) for t in _parse_json_list(row["tags_json"])],
            }
        return result

    def update_meta(
        self,
        meeting_id: str,
        *,
        archived: Optional[bool] = None,
        starred: Optional[bool] = None,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        current = self.get_meta(meeting_id)
        new_archived = current["archived"] if archived is None else bool(archived)
        new_starred = current["starred"] if starred is None else bool(starred)
        new_tags = current["tags"] if tags is None else _normalize_tags(tags)
        tags_json = json.dumps(new_tags, ensure_ascii=False)
        now = time.time()
        with self._connect() as db:
            if self.mysql_dsn:
                db.execute(
                    """INSERT INTO meeting_meta (meeting_id, archived, starred, tags_json, updated_at)
                       VALUES (?,?,?,?,?)
                       ON DUPLICATE KEY UPDATE archived=VALUES(archived), starred=VALUES(starred),
                         tags_json=VALUES(tags_json), updated_at=VALUES(updated_at)""",
                    (meeting_id, int(new_archived), int(new_starred), tags_json, now),
                )
            else:
                db.execute(
                    """INSERT INTO meeting_meta (meeting_id, archived, starred, tags_json, updated_at)
                       VALUES (?,?,?,?,?)
                       ON CONFLICT(meeting_id) DO UPDATE SET archived=excluded.archived,
                         starred=excluded.starred, tags_json=excluded.tags_json, updated_at=excluded.updated_at""",
                    (meeting_id, int(new_archived), int(new_starred), tags_json, now),
                )
        return {
            "meeting_id": meeting_id,
            "archived": new_archived,
            "starred": new_starred,
            "tags": new_tags,
        }

    def all_tags(self) -> list[str]:
        with self._connect() as db:
            rows = db.execute("SELECT tags_json FROM meeting_meta").fetchall()
        tags = set()
        for row in rows:
            for item in _parse_json_list(row["tags_json"]):
                if isinstance(item, str) and item.strip():
                    tags.add(item.strip())
        return sorted(tags)

    def delete_meeting_data(self, meeting_id: str) -> None:
        with self._connect() as db:
            self._begin_write(db)
            ids = db.execute("SELECT item_id FROM action_items WHERE meeting_id=?", (meeting_id,)).fetchall()
            for row in ids:
                db.execute("DELETE FROM action_event_context WHERE event_id IN (SELECT event_id FROM action_progress WHERE item_id=?)", (row["item_id"],))
                db.execute("DELETE FROM action_progress WHERE item_id=?", (row["item_id"],))
                db.execute("DELETE FROM action_tracking WHERE item_id=?", (row["item_id"],))
            db.execute("DELETE FROM meeting_meta WHERE meeting_id=?", (meeting_id,))
            db.execute("DELETE FROM action_items WHERE meeting_id=?", (meeting_id,))

    def _begin_write(self, db):
        if self.mysql_dsn:
            db.begin_write()
        else:
            db.execute("BEGIN IMMEDIATE")

    @staticmethod
    def _event(db, item_id, status, note, kind, *, actor="", before=None, after=None):
        event_id = str(uuid.uuid4())
        db.execute("INSERT INTO action_progress (event_id,item_id,status,note,change_kind,created_at) VALUES (?,?,?,?,?,?)",
                   (event_id, item_id, status, note, kind, time.time()))
        fields = ("title", "owner", "due_date", "status", "group_id")
        details = {"actor": actor, "before": {key: before[key] for key in fields} if before else None,
                   "after": {key: after[key] for key in fields} if after else None}
        db.execute("INSERT INTO action_event_context (event_id,details_json) VALUES (?,?)",
                   (event_id, json.dumps(details, ensure_ascii=False)))

    def _get_action(self, db, item_id):
        return db.execute(ACTION_SELECT + " WHERE a.item_id=?", (item_id,)).fetchone()

    @staticmethod
    def _serialize_action(row: Any) -> dict[str, Any]:
        return {
            "item_id": row["item_id"],
            "meeting_id": row["meeting_id"],
            "title": row["title"],
            "owner": row["owner"],
            "due_date": row["due_date"],
            "status": row["status"],
            "source_segments": [i for i in _parse_json_list(row["source_segments_json"]) if isinstance(i, int)],
            "group_id": row["group_id"],
            "source_task_id": row["source_task_id"] or None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_actions(
        self,
        *,
        status: Optional[str] = None,
        owner: Optional[str] = None,
        meeting_id: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if status is not None and status not in ACTION_STATES:
            raise ValueError("invalid action status")
        limit = max(1, min(int(limit), 500))
        clauses, params = [], []
        if status is not None:
            clauses.append("status=?")
            params.append(status)
        if meeting_id is not None:
            clauses.append("meeting_id=?")
            params.append(meeting_id.strip())
        if owner is not None and owner.strip():
            pattern = f"%{_escape_like(owner.strip().casefold())}%"
            clauses.append("LOWER(owner) LIKE ? ESCAPE '\\\\'" if self.mysql_dsn else "LOWER(owner) LIKE ? ESCAPE '\\'")
            params.append(pattern)
        if query is not None and query.strip():
            pattern = f"%{_escape_like(query.strip().casefold())}%"
            esc = "ESCAPE '\\\\'" if self.mysql_dsn else "ESCAPE '\\'"
            clauses.append(f"(LOWER(title) LIKE ? {esc} OR LOWER(owner) LIKE ? {esc} OR LOWER(meeting_id) LIKE ? {esc})")
            params.extend((pattern, pattern, pattern))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            ACTION_SELECT + f"{where} ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'in_progress' THEN 1 ELSE 2 END, "
            "CASE WHEN due_date='' THEN 1 ELSE 0 END, due_date ASC, updated_at DESC LIMIT ?"
        )
        params.append(limit)
        with self._connect() as db:
            rows = db.execute(sql, tuple(params)).fetchall()
        return [self._serialize_action(row) for row in rows]

    def iter_all_actions(
        self,
        *,
        meeting_ids: Optional[list[str] | set[str] | tuple[str, ...]] = None,
        batch_size: int = 500,
    ):
        """Yield all matching action items without the public API's 500-row cap.

        Uses keyset pagination on item_id so large workspaces never silently
        truncate stalled-action continuity checks.
        """
        step = max(1, min(int(batch_size), 1000))
        if meeting_ids is not None:
            unique_ids = sorted({mid for mid in meeting_ids if mid})
            if not unique_ids:
                return
            for offset in range(0, len(unique_ids), 200):
                chunk = unique_ids[offset:offset + 200]
                placeholders = ",".join("?" for _ in chunk)
                last_id = ""
                while True:
                    sql = (
                        ACTION_SELECT
                        + f" WHERE a.meeting_id IN ({placeholders}) AND a.item_id > ?"
                        " ORDER BY a.item_id ASC LIMIT ?"
                    )
                    with self._connect() as db:
                        rows = db.execute(sql, (*chunk, last_id, step)).fetchall()
                    if not rows:
                        break
                    for row in rows:
                        yield self._serialize_action(row)
                    last_id = rows[-1]["item_id"]
                    if len(rows) < step:
                        break
            return

        last_id = ""
        while True:
            sql = ACTION_SELECT + " WHERE a.item_id > ? ORDER BY a.item_id ASC LIMIT ?"
            with self._connect() as db:
                rows = db.execute(sql, (last_id, step)).fetchall()
            if not rows:
                break
            for row in rows:
                yield self._serialize_action(row)
            last_id = rows[-1]["item_id"]
            if len(rows) < step:
                break

    def create_action(
        self,
        meeting_id: str,
        title: str,
        *,
        owner: str = "",
        due_date: str = "",
        status: str = "pending",
        source_segments: Optional[list[int]] = None,
        source_task_id: str = "",
        related_item_id: Optional[str] = None,
        actor: str = "",
    ) -> dict[str, Any]:
        cleaned_title = (title or "").strip()
        if not cleaned_title or len(cleaned_title) > 500:
            raise ValueError("title must be between 1 and 500 characters")
        if status not in ACTION_STATES:
            raise ValueError("invalid action status")
        cleaned_due = _validate_due_date(due_date)
        cleaned_owner = (owner or "").strip()[:120]
        cleaned_meeting = (meeting_id or "").strip()[:200]
        refs = sorted({i for i in (source_segments or []) if type(i) is int and i >= 0})
        with self._connect() as db:
            self._begin_write(db)
            return self._insert_action(db, cleaned_meeting, cleaned_title, cleaned_owner, cleaned_due, status,
                                       refs, source_task_id, related_item_id, actor)

    def _insert_action(self, db, meeting_id, title, owner, due_date, status, refs, source_task_id, related_item_id, actor):
        item_id, now = str(uuid.uuid4()), time.time()
        group_id = item_id
        if related_item_id:
            related = self._get_action(db, related_item_id)
            if not related:
                raise ValueError("related action not found")
            group_id = related["group_id"]
        db.execute("""INSERT INTO action_items
                   (item_id, meeting_id, title, owner, due_date, status, source_segments_json, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""", (item_id, meeting_id, title, owner, due_date, status,
                    json.dumps(refs), now, now))
        db.execute("INSERT INTO action_tracking (item_id,group_id,source_task_id) VALUES (?,?,?)",
                   (item_id, group_id, source_task_id if refs else ""))
        created = self._get_action(db, item_id)
        self._event(db, item_id, status, "", "imported" if source_task_id else "created", actor=actor, after=created)
        return self._serialize_action(created)

    def update_action(
        self,
        item_id: str,
        *,
        title: Optional[str] = None,
        owner: Optional[str] = None,
        due_date: Optional[str] = None,
        status: Optional[str] = None,
        progress_note: Optional[str] = None,
        related_item_id: Optional[str] = None,
        unlink: bool = False,
        actor: str = "",
    ) -> Optional[dict[str, Any]]:
        with self._connect() as db:
            self._begin_write(db)
            row = self._get_action(db, item_id)
            if not row:
                return None
            new_title = row["title"] if title is None else title.strip()
            if not new_title or len(new_title) > 500:
                raise ValueError("title must be between 1 and 500 characters")
            new_owner = row["owner"] if owner is None else owner.strip()[:120]
            new_due = row["due_date"] if due_date is None else _validate_due_date(due_date)
            new_status = row["status"] if status is None else status
            if new_status not in ACTION_STATES:
                raise ValueError("invalid action status")
            now = time.time()
            note = (progress_note or "").strip()
            if len(note) > 1000:
                raise ValueError("progress note too long")
            if unlink and related_item_id:
                raise ValueError("不能同时关联和解除关联")
            if not db.execute("SELECT item_id FROM action_tracking WHERE item_id=?", (item_id,)).fetchone():
                db.execute("INSERT INTO action_tracking (item_id,group_id,source_task_id) VALUES (?,?,?)", (item_id, row["group_id"], ""))
            if related_item_id:
                if related_item_id == item_id:
                    raise ValueError("cannot link an action to itself")
                related = self._get_action(db, related_item_id)
                if not related:
                    raise ValueError("related action not found")
                # Join the two tracking groups without modifying individual statuses.
                if related["group_id"] != row["group_id"]:
                    db.execute("UPDATE action_tracking SET group_id=? WHERE group_id=?",
                               (related["group_id"], row["group_id"]))
                    self._event(db, item_id, row["status"], "", "linked", actor=actor, before=row,
                                after=self._get_action(db, item_id))
            if unlink:
                group_size = db.execute("SELECT COUNT(*) FROM action_items a LEFT JOIN action_tracking t ON a.item_id=t.item_id WHERE COALESCE(t.group_id,a.item_id)=?",
                                        (row["group_id"],)).fetchone()[0]
                if group_size > 1:
                    db.execute("UPDATE action_tracking SET group_id=? WHERE item_id=?", (str(uuid.uuid4()), item_id))
                    self._event(db, item_id, row["status"], "", "unlinked", actor=actor, before=row,
                                after=self._get_action(db, item_id))
            title_changed = new_title != row["title"]
            refs = "[]" if title_changed else row["source_segments_json"]
            if title_changed:
                db.execute("UPDATE action_tracking SET source_task_id='' WHERE item_id=?", (item_id,))
            db.execute(
                """UPDATE action_items SET title=?, owner=?, due_date=?, status=?, updated_at=?, source_segments_json=?
                   WHERE item_id=?""",
                (new_title, new_owner, new_due, new_status, now, refs, item_id),
            )
            updated = self._get_action(db, item_id)
            if note or (new_title,new_owner,new_due,new_status) != (row["title"],row["owner"],row["due_date"],row["status"]):
                self._event(db, item_id, new_status, note, "updated", actor=actor, before=row, after=updated)
        return self._serialize_action(updated) if updated else None

    def delete_action(self, item_id: str) -> bool:
        with self._connect() as db:
            self._begin_write(db)
            db.execute("DELETE FROM action_event_context WHERE event_id IN (SELECT event_id FROM action_progress WHERE item_id=?)", (item_id,))
            db.execute("DELETE FROM action_progress WHERE item_id=?", (item_id,))
            db.execute("DELETE FROM action_tracking WHERE item_id=?", (item_id,))
            result = db.execute("DELETE FROM action_items WHERE item_id=?", (item_id,))
            return result.rowcount > 0

    def import_from_minutes(self, meeting_id: str, todo_rows: list[dict[str, Any]], source_task_id: str = "", actor: str = "") -> dict[str, Any]:
        added, skipped = [], 0
        meeting_id = (meeting_id or "").strip()[:200]
        with self._connect() as db:
            self._begin_write(db)
            existing = db.execute("SELECT title FROM action_items WHERE meeting_id=?", (meeting_id,)).fetchall()
            seen = {re.sub(r"\s+", "", row["title"]).casefold() for row in existing}
            for todo in todo_rows:
                text = str(todo.get("text") or "").strip()[:500]
                if not text:
                    continue
                key = re.sub(r"\s+", "", text).casefold()
                if key in seen:
                    skipped += 1
                    continue
                seen.add(key)
                refs = todo.get("segments")
                refs = sorted({i for i in refs if type(i) is int and i >= 0}) if isinstance(refs, list) else []
                added.append(self._insert_action(db, meeting_id, text, _guess_owner(text), "", "pending",
                                                 refs, source_task_id, None, actor))
        return {"added": len(added), "skipped": skipped, "items": added}

    def action_progress(self, item_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as db:
            row = self._get_action(db, item_id)
            if not row:
                return None
            members = db.execute(ACTION_SELECT + " WHERE COALESCE(t.group_id,a.item_id)=? ORDER BY a.created_at",
                                 (row["group_id"],)).fetchall()
            ids = [member["item_id"] for member in members]
            placeholders = ",".join("?" for _ in ids)
            events = db.execute(
                f"SELECT p.*, c.details_json FROM action_progress p LEFT JOIN action_event_context c ON p.event_id=c.event_id WHERE p.item_id IN ({placeholders}) ORDER BY p.created_at DESC,p.event_id DESC LIMIT 100",
                ids,
            ).fetchall()
        items = [self._serialize_action(member) for member in members]
        history = []
        for event in events:
            record = dict(event)
            record["details"] = json.loads(record.pop("details_json") or "null")
            history.append(record)
        counts = {"total": len(items), **{status: sum(item["status"] == status for item in items) for status in ACTION_STATES}}
        return {"items": items, "events": history, "counts": counts}

    def action_summary(self, today: str) -> dict[str, Any]:
        today = _validate_due_date(today)
        with self._connect() as db:
            rows = db.execute(ACTION_SELECT + " ORDER BY a.created_at,a.item_id").fetchall()
        def counts():
            return {"total": 0, "pending": 0, "in_progress": 0, "done": 0, "overdue": 0}
        total, owners, meetings, groups = counts(), {}, {}, {}
        for row in rows:
            owner, meeting = row["owner"], row["meeting_id"]
            group = groups.setdefault(row["group_id"], {**counts(), "group_id":row["group_id"],
                                                       "title":row["title"], "meeting_ids":set()})
            if meeting:
                group["meeting_ids"].add(meeting)
            overdue = row["status"] != "done" and bool(row["due_date"]) and row["due_date"] < today
            for target in (total, owners.setdefault(owner, counts()), meetings.setdefault(meeting, counts()), group):
                target["total"] += 1
                target[row["status"]] += 1
                target["overdue"] += int(overdue)
        linked = [dict(group, meeting_ids=sorted(group["meeting_ids"]))
                  for group in groups.values() if len(group["meeting_ids"]) > 1]
        return {"totals":total, "owners":[dict(value, owner=key) for key,value in sorted(owners.items())],
                "meetings":[dict(value, meeting_id=key) for key,value in sorted(meetings.items())],
                "linked_groups":sorted(linked, key=lambda value: (-value["overdue"], -value["total"], value["group_id"]))}
