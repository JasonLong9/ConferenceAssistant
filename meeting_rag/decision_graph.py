"""Temporal decision knowledge graph backed by MySQL or SQLite.

Tracks projects, chronological meeting timelines, decisions (with lifecycle
status), and typed provenance-bound relations without introducing a separate
graph database. All AI-proposed evolution links require explicit same-project
evidence checks before being applied.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .mysql_tasks import MySQLTaskConnection

DECISION_STATUSES = frozenset({"active", "superseded", "proposed", "rejected", "completed"})
RELATION_TYPES = frozenset({
    "supersedes",
    "proposes_change",
    "rejects",
    "spawns_action",
    "completed_in",
    "owned_by",
})
ENTITY_TYPES = frozenset({"decision", "action", "meeting", "person"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SQLITE_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS decision_projects (
        project_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS meeting_timeline (
        meeting_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        meeting_date TEXT NOT NULL,
        sequence_no INTEGER NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS mt_project_date ON meeting_timeline(project_id, meeting_date, sequence_no)",
    """CREATE TABLE IF NOT EXISTS decisions (
        decision_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        meeting_id TEXT NOT NULL DEFAULT '',
        source_task_id TEXT NOT NULL DEFAULT '',
        topic_key TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active',
        owner TEXT NOT NULL DEFAULT '',
        decided_at TEXT NOT NULL DEFAULT '',
        source_segments_json TEXT NOT NULL DEFAULT '[]',
        manual INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS dec_project_status ON decisions(project_id, status, decided_at)",
    "CREATE INDEX IF NOT EXISTS dec_meeting ON decisions(meeting_id)",
    """CREATE TABLE IF NOT EXISTS decision_relations (
        relation_id TEXT PRIMARY KEY,
        from_type TEXT NOT NULL,
        from_id TEXT NOT NULL,
        relation_type TEXT NOT NULL,
        to_type TEXT NOT NULL,
        to_id TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        evidence_meeting_id TEXT NOT NULL DEFAULT '',
        evidence_task_id TEXT NOT NULL DEFAULT '',
        evidence_segments_json TEXT NOT NULL DEFAULT '[]',
        manual INTEGER NOT NULL DEFAULT 0,
        confidence REAL NOT NULL DEFAULT 1.0,
        created_at REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS dr_from ON decision_relations(from_type, from_id)",
    "CREATE INDEX IF NOT EXISTS dr_to ON decision_relations(to_type, to_id)",
)

MYSQL_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS decision_projects (
        project_id VARCHAR(64) PRIMARY KEY,
        name VARCHAR(200) NOT NULL,
        description TEXT NOT NULL,
        created_at DOUBLE NOT NULL,
        updated_at DOUBLE NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS meeting_timeline (
        meeting_id VARCHAR(200) PRIMARY KEY,
        project_id VARCHAR(64) NOT NULL,
        meeting_date VARCHAR(16) NOT NULL,
        sequence_no INT NOT NULL DEFAULT 0,
        updated_at DOUBLE NOT NULL,
        INDEX mt_project_date (project_id, meeting_date, sequence_no)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS decisions (
        decision_id VARCHAR(64) PRIMARY KEY,
        project_id VARCHAR(64) NOT NULL,
        meeting_id VARCHAR(200) NOT NULL DEFAULT '',
        source_task_id VARCHAR(64) NOT NULL DEFAULT '',
        topic_key VARCHAR(120) NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        summary TEXT NOT NULL,
        status VARCHAR(24) NOT NULL DEFAULT 'active',
        owner VARCHAR(120) NOT NULL DEFAULT '',
        decided_at VARCHAR(16) NOT NULL DEFAULT '',
        source_segments_json TEXT NOT NULL,
        manual TINYINT(1) NOT NULL DEFAULT 0,
        created_at DOUBLE NOT NULL,
        updated_at DOUBLE NOT NULL,
        INDEX dec_project_status (project_id, status, decided_at),
        INDEX dec_meeting (meeting_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS decision_relations (
        relation_id VARCHAR(64) PRIMARY KEY,
        from_type VARCHAR(24) NOT NULL,
        from_id VARCHAR(200) NOT NULL,
        relation_type VARCHAR(32) NOT NULL,
        to_type VARCHAR(24) NOT NULL,
        to_id VARCHAR(200) NOT NULL,
        reason TEXT NOT NULL,
        evidence_meeting_id VARCHAR(200) NOT NULL DEFAULT '',
        evidence_task_id VARCHAR(64) NOT NULL DEFAULT '',
        evidence_segments_json TEXT NOT NULL,
        manual TINYINT(1) NOT NULL DEFAULT 0,
        confidence DOUBLE NOT NULL DEFAULT 1.0,
        created_at DOUBLE NOT NULL,
        INDEX dr_from (from_type, from_id),
        INDEX dr_to (to_type, to_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
)


class _ClosingSQLite(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def _validate_date(value: Optional[str]) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if not _DATE_RE.fullmatch(cleaned):
        raise ValueError("date must be YYYY-MM-DD or empty")
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("date is not a valid calendar date") from exc
    return cleaned


def _parse_segments(raw: Any) -> list[int]:
    if isinstance(raw, list):
        return sorted({i for i in raw if type(i) is int and i >= 0})
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return sorted({i for i in val if type(i) is int and i >= 0}) if isinstance(val, list) else []
    except (TypeError, ValueError):
        return []


def _infer_decision_status(text: str) -> str:
    t = text or ""
    if re.search(r"未通过|没有通过|否决|驳回|未获批准|未批准", t):
        return "rejected"
    if re.search(r"未形成共识|待定|待确认|尚待|讨论中|暂未|未确定", t):
        return "proposed"
    if re.search(r"建议|提议|拟将|拟把", t) and not re.search(r"正式决定|正式将|正式批准|已确认|通过", t):
        return "proposed"
    if re.search(r"已确认完成|已完成|已交付|实施完成", t):
        return "completed"
    return "active"


def _row_to_decision(row: Any) -> dict[str, Any]:
    return {
        "decision_id": row["decision_id"],
        "project_id": row["project_id"],
        "meeting_id": row["meeting_id"],
        "source_task_id": row["source_task_id"],
        "topic_key": row["topic_key"],
        "title": row["title"],
        "summary": row["summary"],
        "status": row["status"],
        "owner": row["owner"],
        "decided_at": row["decided_at"],
        "source_segments": _parse_segments(row["source_segments_json"]),
        "manual": bool(row["manual"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_relation(row: Any) -> dict[str, Any]:
    return {
        "relation_id": row["relation_id"],
        "from_type": row["from_type"],
        "from_id": row["from_id"],
        "relation_type": row["relation_type"],
        "to_type": row["to_type"],
        "to_id": row["to_id"],
        "reason": row["reason"],
        "evidence_meeting_id": row["evidence_meeting_id"],
        "evidence_task_id": row["evidence_task_id"],
        "evidence_segments": _parse_segments(row["evidence_segments_json"]),
        "manual": bool(row["manual"]),
        "confidence": float(row["confidence"]),
        "created_at": row["created_at"],
    }


def _norm_key(text: str) -> str:
    return re.sub(r"[^\w]", "", (text or "").casefold())


class DecisionGraphStore:
    """Stores temporal project decisions, meeting timelines, and typed relations."""

    def __init__(self, db_path: str | Path, *, mysql_dsn: Optional[str] = None):
        self.db_path = Path(db_path)
        self.mysql_dsn = mysql_dsn
        if not mysql_dsn:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            for sql in MYSQL_SCHEMA if mysql_dsn else SQLITE_SCHEMA:
                db.execute(sql)
            db.execute("CREATE TABLE IF NOT EXISTS decision_base_status (decision_id VARCHAR(64) PRIMARY KEY, status VARCHAR(24) NOT NULL)")
            self._begin_write(db)
            for row in db.execute("SELECT decision_id,status FROM decisions").fetchall():
                if db.execute("SELECT 1 FROM decision_base_status WHERE decision_id=?", (row["decision_id"],)).fetchone():
                    continue
                status = row["status"]
                # Recover the pre-relation state for records written by earlier versions.
                effect = {"superseded": ("supersedes", "active"), "rejected": ("rejects", "proposed")}.get(status)
                if effect and db.execute("SELECT 1 FROM decision_relations WHERE to_type='decision' AND to_id=? AND from_type='decision' AND relation_type=?", (row["decision_id"], effect[0])).fetchone():
                    status = effect[1]
                db.execute("INSERT INTO decision_base_status VALUES (?,?)", (row["decision_id"], status))
            self._refresh_statuses(db)

    def _begin_write(self, db):
        if self.mysql_dsn:
            db.begin_write()
        else:
            db.execute("BEGIN IMMEDIATE")

    @staticmethod
    def _refresh_statuses(db):
        rows = db.execute("SELECT d.decision_id,d.project_id,d.decided_at,d.status,b.status AS base_status FROM decisions d JOIN decision_base_status b ON d.decision_id=b.decision_id").fetchall()
        records = {r["decision_id"]: r for r in rows}
        effective = {key: r["base_status"] for key, r in records.items()}
        for rel in db.execute("SELECT * FROM decision_relations WHERE from_type='decision' AND to_type='decision'").fetchall():
            source, target = records.get(rel["from_id"]), records.get(rel["to_id"])
            if not source or not target or source["project_id"] != target["project_id"]:
                continue
            if source["base_status"] not in {"active", "completed"} or (source["decided_at"] and target["decided_at"] and source["decided_at"] < target["decided_at"]):
                continue
            if rel["relation_type"] == "supersedes" and target["base_status"] == "active":
                effective[target["decision_id"]] = "superseded"
            elif rel["relation_type"] == "rejects" and target["base_status"] == "proposed":
                effective[target["decision_id"]] = "rejected"
        for key, status in effective.items():
            if status != records[key]["status"]:
                db.execute("UPDATE decisions SET status=?,updated_at=? WHERE decision_id=?", (status,time.time(),key))

    def _connect(self):
        if self.mysql_dsn:
            return MySQLTaskConnection(self.mysql_dsn)
        conn = sqlite3.connect(str(self.db_path), timeout=30, factory=_ClosingSQLite)
        conn.row_factory = sqlite3.Row
        return conn

    # ---- Projects & meeting timelines ----

    def create_project(self, name: str, *, description: str = "", project_id: Optional[str] = None) -> dict[str, Any]:
        cleaned = (name or "").strip()
        if not cleaned or len(cleaned) > 200:
            raise ValueError("project name must be between 1 and 200 characters")
        pid = (project_id or ("proj-" + uuid.uuid4().hex[:12])).strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", pid):
            raise ValueError("invalid project_id")
        now = time.time()
        desc = (description or "").strip()[:1000]
        with self._connect() as db:
            existing = db.execute("SELECT * FROM decision_projects WHERE project_id=?", (pid,)).fetchone()
            if existing:
                db.execute(
                    "UPDATE decision_projects SET name=?, description=?, updated_at=? WHERE project_id=?",
                    (cleaned, desc, now, pid),
                )
                return {
                    "project_id": pid, "name": cleaned, "description": desc,
                    "created_at": existing["created_at"], "updated_at": now,
                }
            db.execute(
                "INSERT INTO decision_projects(project_id,name,description,created_at,updated_at) VALUES (?,?,?,?,?)",
                (pid, cleaned, desc, now, now),
            )
            return {"project_id": pid, "name": cleaned, "description": desc, "created_at": now, "updated_at": now}

    def list_projects(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM decision_projects ORDER BY updated_at DESC, name ASC").fetchall()
            counts = {
                r["project_id"]: r["cnt"]
                for r in db.execute(
                    "SELECT project_id, COUNT(*) AS cnt FROM decisions WHERE status='active' GROUP BY project_id"
                ).fetchall()
            }
            m_counts = {
                r["project_id"]: r["cnt"]
                for r in db.execute(
                    "SELECT project_id, COUNT(*) AS cnt FROM meeting_timeline GROUP BY project_id"
                ).fetchall()
            }
            return [
                {
                    "project_id": r["project_id"], "name": r["name"], "description": r["description"],
                    "active_decisions": counts.get(r["project_id"], 0),
                    "meetings_count": m_counts.get(r["project_id"], 0),
                    "created_at": r["created_at"], "updated_at": r["updated_at"],
                }
                for r in rows
            ]

    def get_project(self, project_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as db:
            r = db.execute("SELECT * FROM decision_projects WHERE project_id=?", (project_id,)).fetchone()
            if not r:
                return None
            return {
                "project_id": r["project_id"], "name": r["name"], "description": r["description"],
                "created_at": r["created_at"], "updated_at": r["updated_at"],
            }

    def delete_project(self, project_id: str) -> bool:
        with self._connect() as db:
            self._begin_write(db)
            row = db.execute("SELECT 1 FROM decision_projects WHERE project_id=?", (project_id,)).fetchone()
            if not row:
                return False
            d_ids = [r["decision_id"] for r in db.execute(
                "SELECT decision_id FROM decisions WHERE project_id=?", (project_id,)
            ).fetchall()]
            for did in d_ids:
                db.execute("DELETE FROM decision_base_status WHERE decision_id=?", (did,))
                db.execute(
                    "DELETE FROM decision_relations WHERE (from_type='decision' AND from_id=?) OR (to_type='decision' AND to_id=?)",
                    (did, did),
                )
            db.execute("DELETE FROM decisions WHERE project_id=?", (project_id,))
            db.execute("DELETE FROM meeting_timeline WHERE project_id=?", (project_id,))
            db.execute("DELETE FROM decision_projects WHERE project_id=?", (project_id,))
            return True

    def bind_meeting(self, project_id: str, meeting_id: str, meeting_date: str, *, sequence_no: int = 0) -> dict[str, Any]:
        if not meeting_id or not meeting_id.strip():
            raise ValueError("meeting_id is required")
        date_str = _validate_date(meeting_date)
        if not date_str:
            raise ValueError("meeting_date (YYYY-MM-DD) is required")
        now = time.time()
        with self._connect() as db:
            self._begin_write(db)
            if not db.execute("SELECT 1 FROM decision_projects WHERE project_id=?", (project_id,)).fetchone():
                raise ValueError("project not found")
            existing = db.execute("SELECT project_id FROM meeting_timeline WHERE meeting_id=?", (meeting_id,)).fetchone()
            if existing:
                if existing["project_id"] != project_id:
                    raise ValueError("会议已绑定其他项目，请先明确处理原项目关联")
                db.execute(
                    "UPDATE meeting_timeline SET project_id=?, meeting_date=?, sequence_no=?, updated_at=? WHERE meeting_id=?",
                    (project_id, date_str, int(sequence_no), now, meeting_id),
                )
            else:
                db.execute(
                    "INSERT INTO meeting_timeline(meeting_id,project_id,meeting_date,sequence_no,updated_at) VALUES (?,?,?,?,?)",
                    (meeting_id, project_id, date_str, int(sequence_no), now),
                )
            db.execute("UPDATE decision_projects SET updated_at=? WHERE project_id=?", (now, project_id))
        return {"meeting_id": meeting_id, "project_id": project_id, "meeting_date": date_str, "sequence_no": int(sequence_no)}

    def list_timeline_meetings(self, project_id: Optional[str] = None) -> list[dict[str, Any]]:
        with self._connect() as db:
            if project_id:
                rows = db.execute(
                    "SELECT * FROM meeting_timeline WHERE project_id=? ORDER BY meeting_date ASC, sequence_no ASC, meeting_id ASC",
                    (project_id,),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM meeting_timeline ORDER BY meeting_date ASC, sequence_no ASC, meeting_id ASC"
                ).fetchall()
            return [
                {
                    "meeting_id": r["meeting_id"], "project_id": r["project_id"],
                    "meeting_date": r["meeting_date"], "sequence_no": r["sequence_no"],
                }
                for r in rows
            ]

    # ---- Decisions CRUD & idempotent import ----

    def create_decision(
        self,
        project_id: str,
        title: str,
        *,
        meeting_id: str = "",
        source_task_id: str = "",
        topic_key: str = "",
        summary: str = "",
        status: str = "active",
        owner: str = "",
        decided_at: str = "",
        source_segments: Optional[list[int]] = None,
        manual: bool = True,
    ) -> dict[str, Any]:
        cleaned = (title or "").strip()
        if not cleaned or len(cleaned) > 500:
            raise ValueError("decision title must be between 1 and 500 characters")
        if status not in DECISION_STATUSES:
            raise ValueError(f"invalid decision status: {status}")
        if status == "active" and _infer_decision_status(cleaned) in {"proposed", "rejected"}:
            status = _infer_decision_status(cleaned)
        date_str = _validate_date(decided_at)
        segs = _parse_segments(source_segments or [])
        now = time.time()
        did = "dec-" + uuid.uuid4().hex[:12]
        with self._connect() as db:
            self._begin_write(db)
            if not db.execute("SELECT 1 FROM decision_projects WHERE project_id=?", (project_id,)).fetchone():
                raise ValueError("project not found")
            if meeting_id:
                binding = db.execute("SELECT project_id FROM meeting_timeline WHERE meeting_id=?", (meeting_id,)).fetchone()
                if binding and binding["project_id"] != project_id:
                    raise ValueError("会议已绑定其他项目")
            if not date_str and meeting_id:
                tl = db.execute("SELECT meeting_date FROM meeting_timeline WHERE meeting_id=?", (meeting_id,)).fetchone()
                if tl:
                    date_str = tl["meeting_date"]
            db.execute(
                """INSERT INTO decisions(decision_id,project_id,meeting_id,source_task_id,topic_key,title,summary,
                    status,owner,decided_at,source_segments_json,manual,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (did, project_id, meeting_id, source_task_id, (topic_key or "").strip()[:120], cleaned,
                 (summary or "").strip()[:2000], status, (owner or "").strip()[:120], date_str,
                 json.dumps(segs), 1 if manual else 0, now, now),
            )
            db.execute("UPDATE decision_projects SET updated_at=? WHERE project_id=?", (now, project_id))
            db.execute("INSERT INTO decision_base_status VALUES (?,?)", (did, status))
            row = db.execute("SELECT * FROM decisions WHERE decision_id=?", (did,)).fetchone()
            return _row_to_decision(row)

    def get_decision(self, decision_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM decisions WHERE decision_id=?", (decision_id,)).fetchone()
            return _row_to_decision(row) if row else None

    def list_decisions(
        self,
        *,
        project_id: Optional[str] = None,
        status: Optional[str] = None,
        meeting_id: Optional[str] = None,
        topic_key: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        if status and status not in DECISION_STATUSES:
            raise ValueError(f"invalid decision status: {status}")
        clauses, params = [], []
        if project_id:
            clauses.append("project_id=?"); params.append(project_id)
        if status:
            clauses.append("status=?"); params.append(status)
        if meeting_id:
            clauses.append("meeting_id=?"); params.append(meeting_id)
        if topic_key:
            clauses.append("topic_key=?"); params.append(topic_key)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._connect() as db:
            rows = db.execute(
                f"SELECT * FROM decisions{where} ORDER BY decided_at ASC, created_at ASC", tuple(params)
            ).fetchall()
            return [_row_to_decision(r) for r in rows]

    def update_decision(
        self,
        decision_id: str,
        *,
        title: Optional[str] = None,
        summary: Optional[str] = None,
        status: Optional[str] = None,
        topic_key: Optional[str] = None,
        owner: Optional[str] = None,
        decided_at: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        now = time.time()
        with self._connect() as db:
            self._begin_write(db)
            row = db.execute("SELECT * FROM decisions WHERE decision_id=?", (decision_id,)).fetchone()
            if not row:
                return None
            new_title = row["title"] if title is None else title.strip()
            if not new_title or len(new_title) > 500:
                raise ValueError("decision title must be between 1 and 500 characters")
            base = db.execute("SELECT status FROM decision_base_status WHERE decision_id=?", (decision_id,)).fetchone()
            new_status = base["status"] if status is None else status
            if new_status not in DECISION_STATUSES:
                raise ValueError(f"invalid decision status: {new_status}")
            if new_status == "active" and _infer_decision_status(new_title) in {"proposed", "rejected"}:
                new_status = _infer_decision_status(new_title)
            new_date = row["decided_at"] if decided_at is None else _validate_date(decided_at)
            new_summary = row["summary"] if summary is None else summary.strip()[:2000]
            new_topic = row["topic_key"] if topic_key is None else topic_key.strip()[:120]
            new_owner = row["owner"] if owner is None else owner.strip()[:120]
            db.execute(
                """UPDATE decisions SET title=?, summary=?, status=?, topic_key=?, owner=?, decided_at=?,
                    manual=1, updated_at=? WHERE decision_id=?""",
                (new_title, new_summary, new_status, new_topic, new_owner, new_date, now, decision_id),
            )
            db.execute("UPDATE decision_base_status SET status=? WHERE decision_id=?", (new_status, decision_id))
            if new_title != row["title"]:
                db.execute("UPDATE decisions SET source_segments_json='[]' WHERE decision_id=?", (decision_id,))
            self._refresh_statuses(db)
            return _row_to_decision(db.execute("SELECT * FROM decisions WHERE decision_id=?", (decision_id,)).fetchone())

    def delete_decision(self, decision_id: str) -> bool:
        with self._connect() as db:
            self._begin_write(db)
            row = db.execute("SELECT 1 FROM decisions WHERE decision_id=?", (decision_id,)).fetchone()
            if not row:
                return False
            db.execute(
                "DELETE FROM decision_relations WHERE (from_type='decision' AND from_id=?) OR (to_type='decision' AND to_id=?)",
                (decision_id, decision_id),
            )
            db.execute("DELETE FROM decisions WHERE decision_id=?", (decision_id,))
            db.execute("DELETE FROM decision_base_status WHERE decision_id=?", (decision_id,))
            self._refresh_statuses(db)
            return True

    def import_from_minutes(
        self,
        project_id: str,
        meeting_id: str,
        task_id: str,
        decision_notes: list[dict[str, Any]],
        *,
        meeting_date: str = "",
        sequence_no: int = 0,
    ) -> dict[str, Any]:
        """Idempotently import extracted decision items from a processed task."""
        if meeting_date:
            self.bind_meeting(project_id, meeting_id, meeting_date, sequence_no=sequence_no)
        existing = self.list_decisions(project_id=project_id, meeting_id=meeting_id)
        seen_keys = {_norm_key(d["title"]) for d in existing}
        added, skipped = [], 0
        for note in decision_notes or []:
            text = (note.get("text") or "").strip() if isinstance(note, dict) else ""
            if not text:
                continue
            key = _norm_key(text)
            if key in seen_keys:
                skipped += 1
                continue
            segs = note.get("segments") or []
            status = _infer_decision_status(text)
            created = self.create_decision(
                project_id, text[:500], meeting_id=meeting_id, source_task_id=task_id,
                status=status, decided_at=meeting_date, source_segments=segs,
                manual=bool(note.get("manual")),
            )
            added.append(created)
            seen_keys.add(key)
        return {"added": added, "skipped": skipped}

    # ---- Typed relations ----

    def add_relation(
        self,
        from_type: str,
        from_id: str,
        relation_type: str,
        to_type: str,
        to_id: str,
        *,
        reason: str = "",
        evidence_meeting_id: str = "",
        evidence_task_id: str = "",
        evidence_segments: Optional[list[int]] = None,
        manual: bool = True,
        confidence: float = 1.0,
    ) -> dict[str, Any]:
        if from_type not in ENTITY_TYPES or to_type not in ENTITY_TYPES:
            raise ValueError("invalid entity type")
        if relation_type not in RELATION_TYPES:
            raise ValueError(f"invalid relation_type: {relation_type}")
        if not from_id or not to_id or (from_type == to_type and from_id == to_id):
            raise ValueError("invalid relation endpoints")
        segs = _parse_segments(evidence_segments or [])
        now = time.time()
        with self._connect() as db:
            self._begin_write(db)
            # Enforce same-project isolation for decision-to-decision relations.
            if from_type == "decision" and to_type == "decision":
                d1 = db.execute("SELECT d.*,b.status AS base_status FROM decisions d JOIN decision_base_status b ON d.decision_id=b.decision_id WHERE d.decision_id=?", (from_id,)).fetchone()
                d2 = db.execute("SELECT d.*,b.status AS base_status FROM decisions d JOIN decision_base_status b ON d.decision_id=b.decision_id WHERE d.decision_id=?", (to_id,)).fetchone()
                if not d1 or not d2:
                    raise ValueError("referenced decision not found")
                if d1["project_id"] != d2["project_id"]:
                    raise ValueError("cannot link decisions from different projects")
                if relation_type in {"supersedes", "rejects"}:
                    required = "active" if relation_type == "supersedes" else "proposed"
                    if d1["base_status"] not in {"active", "completed"} or d2["base_status"] != required:
                        raise ValueError("只有正式决定才能替代有效决定或否决提议")
                    if d1["decided_at"] and d2["decided_at"] and d1["decided_at"] < d2["decided_at"]:
                        raise ValueError("演变关系不能逆转会议日期")
                    if relation_type == "supersedes":
                        edges = db.execute("SELECT from_id,to_id FROM decision_relations WHERE relation_type='supersedes' AND from_type='decision' AND to_type='decision'").fetchall()
                        pending, visited = [to_id], set()
                        while pending:
                            current = pending.pop()
                            if current == from_id:
                                raise ValueError("替代关系不能形成循环")
                            if current not in visited:
                                visited.add(current)
                                pending.extend(e["to_id"] for e in edges if e["from_id"] == current)
            existing = db.execute(
                """SELECT * FROM decision_relations
                    WHERE from_type=? AND from_id=? AND relation_type=? AND to_type=? AND to_id=?""",
                (from_type, from_id, relation_type, to_type, to_id),
            ).fetchone()
            if existing:
                return _row_to_relation(existing)
            rid = "rel-" + uuid.uuid4().hex[:12]
            db.execute(
                """INSERT INTO decision_relations(relation_id,from_type,from_id,relation_type,to_type,to_id,
                    reason,evidence_meeting_id,evidence_task_id,evidence_segments_json,manual,confidence,created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (rid, from_type, from_id, relation_type, to_type, to_id, (reason or "").strip()[:1000],
                 evidence_meeting_id, evidence_task_id, json.dumps(segs), 1 if manual else 0,
                 max(0.0, min(1.0, float(confidence))), now),
            )
            self._refresh_statuses(db)
            return _row_to_relation(db.execute("SELECT * FROM decision_relations WHERE relation_id=?", (rid,)).fetchone())

    def delete_relation(self, relation_id: str) -> bool:
        with self._connect() as db:
            self._begin_write(db)
            row = db.execute("SELECT * FROM decision_relations WHERE relation_id=?", (relation_id,)).fetchone()
            if not row:
                return False
            db.execute("DELETE FROM decision_relations WHERE relation_id=?", (relation_id,))
            self._refresh_statuses(db)
            return True

    def list_relations(self, *, project_id: Optional[str] = None, decision_id: Optional[str] = None) -> list[dict[str, Any]]:
        with self._connect() as db:
            def project_relations(rows):
                records = {r["decision_id"]: r for r in db.execute(
                    "SELECT d.decision_id,d.project_id,d.decided_at,b.status AS base_status FROM decisions d JOIN decision_base_status b ON d.decision_id=b.decision_id"
                ).fetchall()}
                result = []
                for row in rows:
                    rel = _row_to_relation(row)
                    source, target = records.get(rel["from_id"]), records.get(rel["to_id"])
                    if rel["from_type"] == rel["to_type"] == "decision" and rel["relation_type"] in {"supersedes", "rejects"}:
                        desired = "active" if rel["relation_type"] == "supersedes" else "proposed"
                        rel["effective"] = bool(source and target and source["project_id"] == target["project_id"]
                                                and source["base_status"] in {"active", "completed"} and target["base_status"] == desired
                                                and (not source["decided_at"] or not target["decided_at"] or source["decided_at"] >= target["decided_at"]))
                    else:
                        rel["effective"] = True
                    result.append(rel)
                return result
            if decision_id:
                rows = db.execute(
                    """SELECT * FROM decision_relations
                        WHERE (from_type='decision' AND from_id=?) OR (to_type='decision' AND to_id=?)
                        ORDER BY created_at ASC""",
                    (decision_id, decision_id),
                ).fetchall()
                return project_relations(rows)
            if project_id:
                d_ids = [r["decision_id"] for r in db.execute(
                    "SELECT decision_id FROM decisions WHERE project_id=?", (project_id,)
                ).fetchall()]
                if not d_ids:
                    return []
                ph = ",".join("?" for _ in d_ids)
                rows = db.execute(
                    f"""SELECT * FROM decision_relations
                        WHERE (from_type='decision' AND from_id IN ({ph}))
                           OR (to_type='decision' AND to_id IN ({ph}))
                        ORDER BY created_at ASC""",
                    tuple(d_ids) + tuple(d_ids),
                ).fetchall()
                return project_relations(rows)
            return project_relations(db.execute("SELECT * FROM decision_relations ORDER BY created_at ASC").fetchall())

    # ---- Core Temporal Queries ----

    def active_decisions(self, project_id: Optional[str] = None) -> list[dict[str, Any]]:
        items = self.list_decisions(project_id=project_id, status="active")
        rels = self.list_relations(project_id=project_id)
        superseded_count: dict[str, int] = {}
        for rel in rels:
            if rel["relation_type"] == "supersedes" and rel["from_type"] == "decision" and rel["effective"]:
                superseded_count[rel["from_id"]] = superseded_count.get(rel["from_id"], 0) + 1
        for item in items:
            item["supersedes_count"] = superseded_count.get(item["decision_id"], 0)
        return items

    def decision_timeline(self, decision_id: str) -> Optional[dict[str, Any]]:
        root = self.get_decision(decision_id)
        if not root:
            return None
        project_id = root["project_id"]
        all_decisions = {d["decision_id"]: d for d in self.list_decisions(project_id=project_id)}
        all_relations = self.list_relations(project_id=project_id)
        # BFS over decision<->decision relations within the same project
        visited = {decision_id}
        queue = [decision_id]
        chain_rels = []
        seen_rels = set()
        while queue:
            current = queue.pop(0)
            for rel in all_relations:
                if rel["relation_id"] in seen_rels:
                    continue
                is_from = rel["from_type"] == "decision" and rel["from_id"] == current
                is_to = rel["to_type"] == "decision" and rel["to_id"] == current
                if not (is_from or is_to):
                    continue
                chain_rels.append(rel)
                seen_rels.add(rel["relation_id"])
                if rel["from_type"] == "decision" and rel["to_type"] == "decision":
                    other = rel["to_id"] if is_from else rel["from_id"]
                    if other in all_decisions and other not in visited:
                        visited.add(other)
                        queue.append(other)
        nodes = sorted(
            (all_decisions[did] for did in visited if did in all_decisions),
            key=lambda d: (d["decided_at"] or "9999-99-99", d["created_at"]),
        )
        return {"root_decision_id": decision_id, "project_id": project_id, "decisions": nodes, "relations": chain_rels}

    def stalled_actions(self, workspace_meta: Any, *, project_id: Optional[str] = None, min_meetings: int = 3) -> list[dict[str, Any]]:
        """Find linked action groups stalled across >= min_meetings consecutive project meetings.

        Evaluates continuity strictly within each project's chronological
        meeting timeline. Non-consecutive appearances (e.g. meetings 1/3/5),
        cross-project links, unrelated items, and completed chains do not alert.
        Reads all matching actions without a 500-row cap.
        """
        if min_meetings < 2:
            raise ValueError("min_meetings must be >= 2")
        timeline_rows = self.list_timeline_meetings(project_id=project_id)
        if not timeline_rows:
            return []

        project_timelines: dict[str, list[dict[str, Any]]] = {}
        meeting_to_pos: dict[str, dict[str, int]] = {}
        meeting_to_row: dict[str, dict[str, Any]] = {}
        for row in timeline_rows:
            pid = row["project_id"]
            idx = len(project_timelines.setdefault(pid, []))
            project_timelines[pid].append(row)
            meeting_to_pos.setdefault(pid, {})[row["meeting_id"]] = idx
            meeting_to_row[row["meeting_id"]] = row

        target_meetings = set(meeting_to_row)
        if hasattr(workspace_meta, "iter_all_actions"):
            actions = workspace_meta.iter_all_actions(meeting_ids=target_meetings)
        else:
            actions = workspace_meta.list_actions(limit=500)

        # Group strictly by (project_id, group_id) so actions from different projects
        # or unbound meetings never combine into a single streak.
        by_project_group: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for item in actions:
            mid = item.get("meeting_id") or ""
            tl_row = meeting_to_row.get(mid)
            if not tl_row:
                continue
            pid = tl_row["project_id"]
            gid = item.get("group_id") or item["item_id"]
            by_project_group.setdefault((pid, gid), []).append(item)

        def longest_consecutive(indices: list[int]) -> list[int]:
            best: list[int] = []
            current: list[int] = []
            for idx in indices:
                if current and idx == current[-1] + 1:
                    current.append(idx)
                else:
                    current = [idx]
                if len(current) >= len(best):
                    best = list(current)
            return best

        stalled = []
        for (pid, gid), items in by_project_group.items():
            if any(it.get("status") == "done" for it in items):
                continue
            pos_map = meeting_to_pos[pid]
            ordered_indices = sorted({pos_map[it["meeting_id"]] for it in items if it.get("meeting_id") in pos_map})
            streak = longest_consecutive(ordered_indices)
            if len(streak) < min_meetings:
                continue
            tl_list = project_timelines[pid]
            streak_meetings = [tl_list[idx] for idx in streak]
            streak_mids = {m["meeting_id"] for m in streak_meetings}
            ordered_items = sorted(
                items,
                key=lambda it: (pos_map.get(it.get("meeting_id") or "", 0), it.get("created_at") or 0),
            )
            representative = next((it for it in ordered_items if it.get("meeting_id") in streak_mids), ordered_items[0])
            stalled.append({
                "project_id": pid,
                "group_id": gid,
                "title": representative["title"],
                "owner": representative.get("owner", ""),
                "meeting_count": len(streak_meetings),
                "meetings": [
                    {"meeting_id": m["meeting_id"], "meeting_date": m["meeting_date"]}
                    for m in streak_meetings
                ],
                "items": ordered_items,
            })
        stalled.sort(key=lambda r: (-r["meeting_count"], r["project_id"], r["group_id"]))
        return stalled

    def propose_evolution_relations(
        self,
        client: Any,
        project_id: str,
        *,
        apply: bool = False,
    ) -> dict[str, Any]:
        """Ask the configured LLM to propose typed evolution links within ONE project.

        Only accepts links between existing decisions in the same project whose
        referenced IDs are valid and non-identical. Never links across projects.
        """
        decisions = self.list_decisions(project_id=project_id)
        if len(decisions) < 2:
            return {"project_id": project_id, "proposals": [], "applied": []}
        payload = [
            {
                "id": d["decision_id"],
                "date": d["decided_at"],
                "meeting_id": d["meeting_id"],
                "status": d["status"],
                "title": d["title"],
                "summary": d["summary"],
            }
            for d in decisions
        ]
        by_id = {d["decision_id"]: d for d in decisions}
        system = (
            "你是项目决策演变审计员。输入是同一个项目按时间排列的会议决定列表（只属于同一项目）。"
            "识别决定之间的演变关系，relation_type 只能是："
            "supersedes（较新正式决定替代较旧正式决定：from_id 为较新正式决定，to_id 为被替代的较旧正式决定）、"
            "proposes_change（提出修改/调整现有决定但未通过或无共识：from_id 为建议/未共识记录，to_id 为原有效正式决定）、"
            "rejects（正式决定否决某项提议：from_id 为正式决定，to_id 为被否决的提议）。"
            "禁止凭空臆造原因，reason 必须简短并依据输入标题/摘要说明变更原因。"
            "未决建议或无共识讨论（如 status=proposed）不能 supersedes 或 rejects 正式决定！"
            '只输出 JSON：{"relations":[{"from_id":"dec-...","relation_type":"supersedes","to_id":"dec-...","reason":"原因","confidence":0.9}]}。'
        )
        raw = client.complete_json(system, json.dumps(payload, ensure_ascii=False))
        proposals = []
        applied = []
        for item in (raw.get("relations") or []) if isinstance(raw, dict) else []:
            if not isinstance(item, dict):
                continue
            fid, tid, rtype = item.get("from_id"), item.get("to_id"), item.get("relation_type")
            if fid not in by_id or tid not in by_id or fid == tid or rtype not in {"supersedes", "proposes_change", "rejects"}:
                continue
            fdec, tdec = by_id[fid], by_id[tid]
            # Guardrails: proposed/rejected entries cannot supersede active decisions.
            if rtype == "supersedes":
                if fdec["status"] in {"proposed", "rejected"}:
                    continue
                if fdec["decided_at"] and tdec["decided_at"] and fdec["decided_at"] < tdec["decided_at"]:
                    continue
            if rtype == "rejects" and fdec["status"] in {"proposed", "rejected"}:
                continue
            conf = float(item.get("confidence", 0.8)) if isinstance(item.get("confidence"), (int, float)) else 0.8
            ev = fdec
            prop = {
                "from_id": fid, "relation_type": rtype, "to_id": tid,
                "reason": str(item.get("reason") or "")[:500],
                "confidence": round(max(0.0, min(1.0, conf)), 3),
                "evidence_meeting_id": ev["meeting_id"],
                "evidence_task_id": ev["source_task_id"],
                "evidence_segments": ev["source_segments"],
            }
            proposals.append(prop)
            if apply and conf >= 0.7:
                try:
                    rel = self.add_relation(
                    "decision", fid, rtype, "decision", tid,
                    reason=prop["reason"],
                    evidence_meeting_id=prop["evidence_meeting_id"],
                    evidence_task_id=prop["evidence_task_id"],
                    evidence_segments=prop["evidence_segments"],
                    manual=False,
                    confidence=prop["confidence"],
                    )
                except ValueError:
                    # The persistent write performs the authoritative validation.
                    proposals.pop()
                else:
                    applied.append(rel)
        return {"project_id": project_id, "proposals": proposals, "applied": applied}

    def query_intent(self, question: str) -> Optional[str]:
        q = re.sub(r"\s+", "", question or "")
        if re.search(r"(?:哪些|什么).{0,10}(?:待办|任务|事项).{0,10}(?:连续|多次|一直).{0,8}(?:未完成|没有完成|没完成|逾期|滞留)", q):
            return "stalled_actions"
        if re.search(r"(?:当前|目前|现在).{0,8}(?:仍然)?(?:有效|现行|生效).{0,6}(?:决定|决策|决议)", q):
            return "active_decisions"
        if re.search(r"(?:最初|原来|原本).{0,12}(?:为什么|为何).{0,12}(?:改|变|调整|替代)|决策(?:演变|演进|时间线|变更历史)", q):
            return "evolution_timeline"
        return None

    def answer_structured_query(
        self,
        question: str,
        workspace_meta: Any = None,
        *,
        allowed_meeting_ids: Optional[frozenset[str]] = None,
        meeting_ids: Optional[tuple[str, ...]] = None,
    ) -> Optional[dict[str, Any]]:
        """Answer temporal decision/stalled-action questions directly from the graph."""
        intent = self.query_intent(question)
        if not intent:
            return None
        scope = set(meeting_ids) if meeting_ids else None
        named_projects = {p["project_id"] for p in self.list_projects() if p["name"] and p["name"] in question}

        def in_scope(mid: str) -> bool:
            if not mid:
                return allowed_meeting_ids is None and scope is None
            if allowed_meeting_ids is not None and mid not in allowed_meeting_ids:
                return False
            if scope is not None and mid not in scope:
                return False
            return True

        def make_doc(key: str, mid: str, title: str, task_id: str, segs: list[int]) -> dict[str, Any]:
            doc = {
                "chunk_id": key,
                "meeting_id": mid or "decision-graph",
                "meeting_name": mid or "决策知识库",
                "source_type": "decision_graph",
                "speaker_id": None,
                "start_time": None,
                "end_time": None,
                "content": title,
            }
            doc["source_segments"] = segs
            if task_id:
                doc["task_id"] = task_id
            return doc

        docs: list[dict[str, Any]] = []
        checks: list[dict[str, Any]] = []
        lines: list[str] = []

        if intent == "active_decisions":
            items = [d for d in self.active_decisions() if in_scope(d["meeting_id"])
                     and (not named_projects or d["project_id"] in named_projects)]
            topic = re.search(r"(?:有效|现行|生效)(?:的)?(.{1,6}?)(?:决定|决策|决议)", question)
            if topic:
                keyword = topic.group(1).strip("的")
                if keyword and keyword not in {"所有", "全部", "各项", "各个", "一切", "每项", "每个"}:
                    keyword = re.sub(r"^(?:所有|全部|各项|各个)的", "", keyword)
                    items = [d for d in items if keyword in (d["title"] + d["topic_key"] + d["summary"])]
            if not items:
                return None
            for d in items:
                cid = f"dg-{d['decision_id']}"
                label = f"[{d['decided_at']}] " if d["decided_at"] else ""
                note = f"（替代了 {d['supersedes_count']} 项旧决定）" if d.get("supersedes_count") else ""
                claim = f"{label}{d['title']}{note}"
                docs.append(make_doc(cid, d["meeting_id"], d["title"], d["source_task_id"], d["source_segments"]))
                checks.append({"claim": claim, "resolved_chunk_id": cid, "id_valid": True, "semantic_support": None})
                lines.append(f"• {claim} [{cid}]")
            return {
                "status": "answered",
                "answer": "当前仍然有效的决定（来自决策知识库）：\n" + "\n".join(lines),
                "retrieval_results": docs,
                "citation_checks": checks,
                "evidence_reason": "decision_graph",
                "trace": [{"node": "decision_graph", "action": intent, "retrieval_mode": "decision_graph"}],
            }

        if intent == "stalled_actions" and workspace_meta is not None:
            stalled = self.stalled_actions(workspace_meta, min_meetings=3)
            filtered = []
            for row in stalled:
                if named_projects and row.get("project_id") not in named_projects:
                    continue
                if all(in_scope(m["meeting_id"]) for m in row["meetings"]) and all(
                    in_scope(it.get("meeting_id") or "") for it in row["items"]
                ):
                    filtered.append(row)
            if not filtered:
                return None
            for row in filtered:
                first_item = row["items"][0]
                cid = f"dg-act-{row['group_id']}"
                m_list = "、".join(f"{m['meeting_date'] or m['meeting_id']}" for m in row["meetings"])
                claim = f"{row['title']}（负责人：{row['owner'] or '未指定'}，连续 {row['meeting_count']} 场未完成：{m_list}）"
                docs.append(make_doc(cid, first_item.get("meeting_id") or "", row["title"],
                                     first_item.get("source_task_id") or "", first_item.get("source_segments") or []))
                checks.append({"claim": claim, "resolved_chunk_id": cid, "id_valid": True, "semantic_support": None})
                lines.append(f"• {claim} [{cid}]")
            return {
                "status": "answered",
                "answer": "连续 3 次及以上会议未完成的滞留待办（来自决策知识库）：\n" + "\n".join(lines),
                "retrieval_results": docs,
                "citation_checks": checks,
                "evidence_reason": "decision_graph",
                "trace": [{"node": "decision_graph", "action": intent, "retrieval_mode": "decision_graph"}],
            }

        if intent == "evolution_timeline":
            rels = [r for r in self.list_relations() if r["effective"] and r["relation_type"] in {"supersedes", "proposes_change", "rejects"}]
            if not rels:
                return None
            decisions = {d["decision_id"]: d for d in self.list_decisions() if in_scope(d["meeting_id"])
                         and (not named_projects or d["project_id"] in named_projects)}
            matched_rels = [r for r in rels if r["from_id"] in decisions and r["to_id"] in decisions]
            if not matched_rels:
                return None
            rel_zh = {"supersedes": "替代了", "proposes_change": "提议修改", "rejects": "否决了"}
            for r in matched_rels:
                fd, td = decisions[r["from_id"]], decisions[r["to_id"]]
                cid = f"dg-rel-{r['relation_id']}"
                reason = f"（原因：{r['reason']}）" if r["reason"] else ""
                claim = f"[{fd['decided_at']}] {fd['title']} {rel_zh.get(r['relation_type'], r['relation_type'])} [{td['decided_at']}] {td['title']}{reason}"
                docs.append(make_doc(cid, fd["meeting_id"], fd["title"], fd["source_task_id"], fd["source_segments"]))
                target_cid = cid + "-previous"
                docs.append(make_doc(target_cid, td["meeting_id"], td["title"], td["source_task_id"], td["source_segments"]))
                for source_id in (cid, target_cid):
                    checks.append({"claim": claim, "resolved_chunk_id": source_id, "id_valid": True, "semantic_support": None})
                lines.append(f"• {claim} [{cid}] [{target_cid}]")
            return {
                "status": "answered",
                "answer": "决定演变记录（来自决策知识库）：\n" + "\n".join(lines),
                "retrieval_results": docs,
                "citation_checks": checks,
                "evidence_reason": "decision_graph",
                "trace": [{"node": "decision_graph", "action": intent, "retrieval_mode": "decision_graph"}],
            }

        return None


__all__ = ["DecisionGraphStore", "DECISION_STATUSES", "RELATION_TYPES", "ENTITY_TYPES"]
