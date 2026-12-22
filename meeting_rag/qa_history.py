"""Persistent per-user QA history backed by MySQL or SQLite."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from .mysql_tasks import MySQLTaskConnection

SQLITE_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS qa_turns (
        turn_id TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        meeting_id TEXT NOT NULL,
        question TEXT NOT NULL,
        status TEXT NOT NULL,
        answer TEXT NOT NULL,
        sources_json TEXT NOT NULL,
        evidence_reason TEXT,
        created_at REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS qa_turns_scope ON qa_turns (username, meeting_id, created_at DESC, turn_id DESC)",
)

MYSQL_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS qa_turns (
        turn_id VARCHAR(64) PRIMARY KEY,
        username VARCHAR(64) NOT NULL,
        meeting_id VARCHAR(200) NOT NULL,
        question TEXT NOT NULL,
        status VARCHAR(16) NOT NULL,
        answer LONGTEXT NOT NULL,
        sources_json LONGTEXT NOT NULL,
        evidence_reason TEXT,
        created_at DOUBLE NOT NULL,
        INDEX qa_turns_scope (username, meeting_id, created_at DESC, turn_id DESC)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
)


class _ClosingSQLite(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


class QAHistoryStore:
    """Stores multi-turn conversation items scoped by user and meeting."""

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

    def save_turn(
        self,
        username: str,
        meeting_id: str,
        question: str,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        turn_id = str(uuid.uuid4())
        created_at = time.time()
        scope = (meeting_id or "").strip()
        status = str(result.get("status") or "abstained")
        answer = str(result.get("answer") or "")
        sources = result.get("sources") or []
        evidence_reason = result.get("evidence_reason")
        if evidence_reason is not None:
            evidence_reason = str(evidence_reason)[:2000]
        # Keep the existing schema and remain compatible with earlier rows
        # containing a plain list of sources.
        task_id = result.get("task_id")
        meeting_ids = result.get("meeting_ids")
        sources_json = json.dumps({"sources": sources, "task_id": task_id, "meeting_ids": meeting_ids}
                                  if task_id or meeting_ids else sources,
                                  ensure_ascii=False)
        with self._connect() as db:
            db.execute(
                """INSERT INTO qa_turns
                   (turn_id, username, meeting_id, question, status, answer, sources_json, evidence_reason, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (turn_id, username, scope, question, status, answer, sources_json, evidence_reason, created_at),
            )
        return {
            "turn_id": turn_id,
            "meeting_id": "" if meeting_ids else scope,
            "question": question,
            "status": status,
            "answer": answer,
            "sources": sources,
            "task_id": task_id,
            "meeting_ids": meeting_ids,
            "evidence_reason": evidence_reason,
            "created_at": created_at,
        }

    def _task_filter(self, task_id):
        if task_id is None:
            return "", []
        value = "JSON_EXTRACT(sources_json, '$.task_id')"
        if self.mysql_dsn:
            value = "JSON_UNQUOTE(" + value + ")"
        return f" AND COALESCE({value}, '')=?", [task_id]

    def list_turns(self, username: str, meeting_id: str = "", *, limit: int = 50,
                   task_id: Optional[str] = None) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        scope = (meeting_id or "").strip()
        task_filter, args = self._task_filter(task_id)
        with self._connect() as db:
            rows = db.execute(
                f"""SELECT turn_id, meeting_id, question, status, answer, sources_json, evidence_reason, created_at
                   FROM qa_turns
                   WHERE username=? AND meeting_id=? {task_filter}
                   ORDER BY created_at DESC, turn_id DESC
                   LIMIT ?""",
                (username, scope, *args, limit),
            ).fetchall()
        turns = []
        for row in reversed(rows):
            try:
                sources = json.loads(row["sources_json"] or "[]")
            except (TypeError, ValueError):
                sources = []
            task_id = sources.get("task_id") if isinstance(sources, dict) else None
            meeting_ids = sources.get("meeting_ids") if isinstance(sources, dict) else None
            if isinstance(sources, dict):
                sources = sources.get("sources", [])
            turns.append({
                "turn_id": row["turn_id"],
                "meeting_id": "" if meeting_ids else row["meeting_id"],
                "meeting_ids": meeting_ids,
                "question": row["question"],
                "status": row["status"],
                "answer": row["answer"],
                "sources": sources,
                "task_id": task_id,
                "evidence_reason": row["evidence_reason"],
                "created_at": row["created_at"],
            })
        return turns

    def delete_turn(self, username: str, turn_id: str) -> bool:
        with self._connect() as db:
            result = db.execute(
                "DELETE FROM qa_turns WHERE username=? AND turn_id=?",
                (username, turn_id),
            )
            return result.rowcount > 0

    def delete_turns(self, username: str, meeting_id: Optional[str] = None,
                     *, task_id: Optional[str] = None) -> int:
        task_filter, args = self._task_filter(task_id)
        with self._connect() as db:
            if meeting_id is None:
                result = db.execute("DELETE FROM qa_turns WHERE username=?" + task_filter, (username, *args))
            else:
                result = db.execute(
                    "DELETE FROM qa_turns WHERE username=? AND meeting_id=?" + task_filter,
                    (username, meeting_id.strip(), *args),
                )
            return result.rowcount

    def delete_meeting(self, meeting_id: str) -> int:
        meeting_id = meeting_id.strip()
        with self._connect() as db:
            removed = db.execute("DELETE FROM qa_turns WHERE meeting_id=?", (meeting_id,)).rowcount
            rows = db.execute("SELECT turn_id,sources_json FROM qa_turns WHERE meeting_id='' OR meeting_id LIKE ?", ("@multi:%",)).fetchall()
            for row in rows:
                try:
                    payload = json.loads(row["sources_json"] or "[]")
                except (TypeError, ValueError):
                    continue
                selection = (payload.get("meeting_ids") or []) if isinstance(payload, dict) else []
                sources = (payload.get("sources") or []) if isinstance(payload, dict) else payload
                if meeting_id in selection or any(source.get("meeting_id") == meeting_id for source in sources):
                    removed += db.execute("DELETE FROM qa_turns WHERE turn_id=?", (row["turn_id"],)).rowcount
            return removed
