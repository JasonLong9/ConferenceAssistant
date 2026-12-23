"""Durable single-worker ingestion pipeline for meeting material.

The module deliberately keeps transport (FastAPI) separate from execution. A
database job row is the hand-off between the API process and ``run_worker``;
there is no in-memory queue and unfinished work can be reclaimed after a
worker lease expires.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Optional
from .media import PermanentProcessingError, make_plan, extract_segment, media_tool, decode_check, audio_duration
from .worker_lock import pid_alive
from .sql_queries import TASK_INDEXES, TASK_STATUS_SQL, task_page_query, page_result

SUPPORTED = {".wav", ".mp3", ".m4a", ".mp4", ".webm", ".txt", ".md", ".vtt", ".srt"}
AUDIO = {".wav", ".mp3", ".m4a", ".webm", ".mp4"}
VIDEO = {".mp4"}
TEXT = {".txt", ".md", ".vtt", ".srt"}
logger = logging.getLogger(__name__)
SEGMENT_STRATEGY_VERSION = "audio-segments-v1"
ASR_CONFIG_VERSION = "faster-whisper-v2:beam1:vad:word-spans:temp0"
SEGMENT_SECONDS = 300
SEGMENT_OVERLAP_SECONDS = 1
RECORDING_FINALIZE_LEASE = 60
INDEX_LEASE = 300
TASK_LEASE_PREDICATE = "task_id=? AND status='running' AND worker_id=? AND lease_until>?"
RECORDING_PART_MAX_BYTES = 8 * 1024 * 1024


class LeaseLost(RuntimeError):
    """An expired or superseded attempt may no longer publish."""


@contextmanager
def keep_lease(renew, lease_seconds):
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(min(30, lease_seconds / 3)):
            try:
                if not renew():
                    return
            except Exception:
                logger.exception("lease renewal failed; publication will recheck ownership")
                return

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


class _ClosingConnection(sqlite3.Connection):
    def begin_write(self):
        self.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()



def local_summary(text: str) -> str:
    """Deterministic offline fallback; it never pretends to be an LLM summary."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    selected = lines[:8]
    return "## 会议纪要（本地提取）\n\n" + "\n".join(f"- {line}" for line in selected)


def _now() -> float:
    return time.time()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class TaskStore:
    """Durable task and recording-session state."""

    def __init__(self, db_path: str | Path, storage_dir: str | Path, *, max_bytes: int = 2 * 1024**3,
                 mysql_dsn=None):
        self.db_path = Path(db_path)
        self.mysql_dsn = mysql_dsn
        self.storage_dir = Path(storage_dir)
        self.max_bytes = max_bytes
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if mysql_dsn:
            from .mysql_tasks import MYSQL_TASK_SCHEMA
            with self._connect() as db:
                for sql in MYSQL_TASK_SCHEMA:
                    db.execute(sql)
                db.begin_write()
                session_columns = {row[0] for row in db.execute("SHOW COLUMNS FROM recording_sessions")}
                for name, definition in (("finalize_owner", "VARCHAR(64)"), ("finalize_until", "DOUBLE")):
                    if name not in session_columns:
                        db.execute(f"ALTER TABLE recording_sessions ADD COLUMN {name} {definition}")
            return
        with self._connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS processing_tasks (
                    task_id TEXT PRIMARY KEY, meeting_id TEXT NOT NULL,
                    status TEXT NOT NULL, stage TEXT NOT NULL, progress INTEGER NOT NULL,
                    input_path TEXT NOT NULL, input_kind TEXT NOT NULL,
                    source_id TEXT,
                    result_path TEXT, error TEXT, checkpoint_json TEXT,
                    worker_id TEXT, lease_until REAL, created_at REAL NOT NULL,
                    updated_at REAL NOT NULL, idempotency_key TEXT UNIQUE,
                    attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 2);
                CREATE TABLE IF NOT EXISTS processing_sources (
                    source_id TEXT PRIMARY KEY, meeting_id TEXT NOT NULL, filename TEXT NOT NULL,
                    media_type TEXT NOT NULL, sha256 TEXT NOT NULL, content_version TEXT NOT NULL,
                    processing_method TEXT NOT NULL, created_at REAL NOT NULL,
                    UNIQUE(meeting_id, sha256, content_version));
                CREATE TABLE IF NOT EXISTS index_jobs (
                    task_id TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'queued',
                    worker_id TEXT, lease_until REAL, error TEXT, updated_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS recording_sessions (
                    session_id TEXT PRIMARY KEY, meeting_id TEXT NOT NULL,
                    status TEXT NOT NULL, next_sequence INTEGER NOT NULL DEFAULT 0,
                    final_task_id TEXT,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS recording_parts (
                    session_id TEXT NOT NULL, sequence INTEGER NOT NULL,
                    path TEXT NOT NULL, byte_count INTEGER NOT NULL, sha256 TEXT NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL,
                    PRIMARY KEY(session_id, sequence),
                    FOREIGN KEY(session_id) REFERENCES recording_sessions(session_id));
            """)
            db.begin_write()
            columns = {row[1] for row in db.execute("PRAGMA table_info(processing_tasks)").fetchall()}
            if "attempts" not in columns:
                db.execute("ALTER TABLE processing_tasks ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
            if "max_attempts" not in columns:
                db.execute("ALTER TABLE processing_tasks ADD COLUMN max_attempts INTEGER NOT NULL DEFAULT 2")
            if "source_id" not in columns:
                db.execute("ALTER TABLE processing_tasks ADD COLUMN source_id TEXT")
            if "worker_pid" not in columns:
                db.execute("ALTER TABLE processing_tasks ADD COLUMN worker_pid INTEGER")
            session_columns = {row[1] for row in db.execute("PRAGMA table_info(recording_sessions)").fetchall()}
            if "final_task_id" not in session_columns:
                db.execute("ALTER TABLE recording_sessions ADD COLUMN final_task_id TEXT")
            if "finalize_owner" not in session_columns:
                db.execute("ALTER TABLE recording_sessions ADD COLUMN finalize_owner TEXT")
            if "finalize_until" not in session_columns:
                db.execute("ALTER TABLE recording_sessions ADD COLUMN finalize_until REAL")
            for sql in TASK_INDEXES:
                db.execute(sql)

    def _connect(self):
        if self.mysql_dsn:
            from .mysql_tasks import MySQLTaskConnection
            return MySQLTaskConnection(self.mysql_dsn)
        db = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None, factory=_ClosingConnection)
        db.row_factory = sqlite3.Row
        return db

    def create_session(self, meeting_id: str) -> dict[str, Any]:
        if not isinstance(meeting_id, str) or not meeting_id.strip():
            raise ValueError("meeting_id must be nonempty")
        session_id, now = str(uuid.uuid4()), _now()
        with self._connect() as db:
            db.execute("INSERT INTO recording_sessions(session_id,meeting_id,status,next_sequence,final_task_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                       (session_id, meeting_id, "recording", 0, None, now, now))
        return {"session_id": session_id, "meeting_id": meeting_id, "next_sequence": 0, "status": "recording"}

    def save_part(self, session_id: str, sequence: int, content: bytes, extension: str = ".webm") -> dict[str, Any]:
        if sequence < 0 or len(content) == 0:
            raise ValueError("sequence must be nonnegative and content must not be empty")
        if len(content) > RECORDING_PART_MAX_BYTES:
            raise ValueError("recording part exceeds size limit")
        extension = extension.lower() if extension.startswith(".") else "." + extension.lower()
        if extension not in AUDIO:
            raise ValueError("recording parts must use an audio/media extension")
        digest = hashlib.sha256(content).hexdigest()
        directory = self.storage_dir / "recordings" / session_id
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / f"part-{sequence:08d}{extension}"
        with self._connect() as db:
            db.begin_write()
            session = db.execute("SELECT * FROM recording_sessions WHERE session_id=?", (session_id,)).fetchone()
            if not session:
                raise KeyError("recording session not found")
            if session["status"] != "recording":
                raise ValueError("recording session is already finalized")
            existing = db.execute("SELECT * FROM recording_parts WHERE session_id=? AND sequence=?", (session_id, sequence)).fetchone()
            if existing:
                if existing["sha256"] != digest:
                    raise ValueError("sequence already exists with different content")
                return dict(existing)
            if sequence != session["next_sequence"]:
                raise ValueError(f"expected sequence {session['next_sequence']}, got {sequence}")
            temp = destination.with_suffix(destination.suffix + ".tmp")
            temp.write_bytes(content)
            os.replace(temp, destination)
            now = _now()
            db.execute("INSERT INTO recording_parts VALUES (?,?,?,?,?,?,?)",
                       (session_id, sequence, str(destination), len(content), digest, 1, now))
            db.execute("UPDATE recording_sessions SET next_sequence=?, updated_at=? WHERE session_id=?",
                       (sequence + 1, now, session_id))
            return {"session_id": session_id, "sequence": sequence, "byte_count": len(content), "sha256": digest, "acknowledged": True}

    def finalize_session(self, session_id: str, *, extension: str = ".webm", expected_parts: Optional[int] = None) -> str:
        owner = uuid.uuid4().hex
        with self._connect() as db:
            db.begin_write()
            session = db.execute("SELECT * FROM recording_sessions WHERE session_id=?", (session_id,)).fetchone()
            parts = db.execute("SELECT * FROM recording_parts WHERE session_id=? ORDER BY sequence", (session_id,)).fetchall()
            if not session:
                raise KeyError("recording session not found")
            if session["final_task_id"]:
                return session["final_task_id"]
            now = _now()
            if session["status"] != "recording" and not (
                session["status"] == "finalizing" and (session["finalize_until"] or 0) <= now
            ):
                raise ValueError("recording session is being finalized")
            if expected_parts is not None and (expected_parts < 1 or len(parts) != expected_parts):
                raise ValueError("recording parts do not match expected count")
            if not parts or [p["sequence"] for p in parts] != list(range(len(parts))):
                raise ValueError("recording parts are incomplete")
            meeting_id = session["meeting_id"]
            db.execute("""UPDATE recording_sessions SET status='finalizing',updated_at=?,
                       finalize_owner=?,finalize_until=? WHERE session_id=?""",
                       (now, owner, now + RECORDING_FINALIZE_LEASE, session_id))
            db.commit()
        assembled = self.storage_dir / "inputs" / f"{session_id}.webm"
        joined = assembled.with_suffix(f".{owner}.joined.webm")
        temp = assembled.with_suffix(f".{owner}.tmp.webm")
        try:
            assembled.parent.mkdir(parents=True, exist_ok=True)
            with keep_lease(lambda: self._renew_recording(session_id, owner), RECORDING_FINALIZE_LEASE):
                checksum = self._rebuild_recording(parts, joined, temp)
                with self._connect() as db:
                    db.begin_write()
                    now = _now()
                    updated = db.execute("""UPDATE recording_sessions SET updated_at=?
                        WHERE session_id=? AND status='finalizing' AND finalize_owner=? AND finalize_until>?""",
                                         (now, session_id, owner, now))
                    if updated.rowcount != 1:
                        raise LeaseLost("recording finalization lease expired")
                    source_id = self._create_source(db, meeting_id, assembled.name, ".webm", checksum, "recording")
                    task_id = self._create_task(db, meeting_id, assembled, "recording", f"recording:{session_id}", source_id)
                    os.replace(temp, assembled)
                    db.execute("""UPDATE recording_sessions SET status='finalized',final_task_id=?,
                        updated_at=?,finalize_owner=NULL,finalize_until=NULL WHERE session_id=?""",
                               (task_id, now, session_id))
                    db.commit()
            return task_id
        except Exception:
            with self._connect() as db:
                db.execute("""UPDATE recording_sessions SET status='recording',updated_at=?,
                    finalize_owner=NULL,finalize_until=NULL
                    WHERE session_id=? AND status='finalizing' AND finalize_owner=?""",
                           (_now(), session_id, owner))
            raise
        finally:
            joined.unlink(missing_ok=True)
            temp.unlink(missing_ok=True)

    def _renew_recording(self, session_id, owner):
        with self._connect() as db:
            now = _now()
            return db.execute("""UPDATE recording_sessions SET finalize_until=?
                WHERE session_id=? AND status='finalizing' AND finalize_owner=? AND finalize_until>?""",
                              (now + RECORDING_FINALIZE_LEASE, session_id, owner, now)).rowcount == 1

    @staticmethod
    def _rebuild_recording(parts, joined, temp):
        # One MediaRecorder session: ordered container bytes, not concat demuxer files.
        with joined.open("wb") as out:
            for part in parts:
                path = Path(part["path"])
                if path.stat().st_size != part["byte_count"] or _sha256(path) != part["sha256"]:
                    raise ValueError("recording part integrity check failed")
                with path.open("rb") as source:
                    shutil.copyfileobj(source, out, length=1024 * 1024)
        completed = subprocess.run([media_tool("ffmpeg"), "-v", "error", "-xerror", "-y", "-i", str(joined),
                                    "-map", "0:a:0", "-c:a", "libopus", str(temp)], capture_output=True)
        if completed.returncode:
            raise PermanentProcessingError("recording rebuild failed")
        decode_check(temp)
        audio_duration(temp)
        return _sha256(temp)

    def submit_file(self, meeting_id: str, filename: str, content: bytes, *, idempotency_key: Optional[str] = None,
                    config_version: str = "processing-v1") -> str:
        if not isinstance(meeting_id, str) or not meeting_id.strip():
            raise ValueError("meeting_id must be nonempty")
        suffix = Path(filename).suffix.lower()
        if suffix not in SUPPORTED:
            raise ValueError(f"unsupported file type: {suffix or 'none'}")
        if not content or len(content) > self.max_bytes:
            raise ValueError("empty or oversized input")
        digest = hashlib.sha256(content).hexdigest()
        key = idempotency_key or f"{meeting_id}:{digest}:{config_version}"
        with self._connect() as db:
            db.begin_write()
            existing = db.execute("SELECT task_id FROM processing_tasks WHERE idempotency_key=?", (key,)).fetchone()
            if existing:
                return existing[0]
            destination = self.storage_dir / "inputs" / f"{digest}{suffix}"
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                temp = destination.with_suffix(destination.suffix + ".tmp")
                temp.write_bytes(content)
                os.replace(temp, destination)
            source_id = self._create_source(db, meeting_id, filename, suffix, digest, "upload", content_version=config_version)
            return self._create_task(db, meeting_id, destination, "upload", key, source_id)

    def submit_stream(self, meeting_id: str, filename: str, stream, *, idempotency_key: Optional[str] = None,
                      config_version: str = "processing-v1", asr_hotwords: str = "") -> str:
        """Persist an UploadFile-like stream without buffering it in RAM."""
        if not isinstance(meeting_id, str) or not meeting_id.strip():
            raise ValueError("meeting_id must be nonempty")
        suffix = Path(filename).suffix.lower()
        if suffix not in SUPPORTED:
            raise ValueError(f"unsupported file type: {suffix or 'none'}")
        if asr_hotwords:
            from .audio_speakers import normalize_upload_hotwords
            from .chunks import digest as config_digest
            if suffix not in AUDIO:
                raise ValueError("专名词表仅用于音视频资料")
            asr_hotwords = normalize_upload_hotwords(asr_hotwords)
            if asr_hotwords:
                config_version = "asr:" + config_digest([config_version, asr_hotwords])
        temp_dir = self.storage_dir / "incoming"
        temp_dir.mkdir(parents=True, exist_ok=True)
        temp = temp_dir / f"{uuid.uuid4()}.upload"
        digest = hashlib.sha256()
        total = 0
        try:
            with temp.open("wb") as out:
                while True:
                    block = stream.read(1024 * 1024)
                    if not block:
                        break
                    total += len(block)
                    if total > self.max_bytes:
                        raise ValueError("input exceeds configured size limit")
                    digest.update(block)
                    out.write(block)
            if total == 0:
                raise ValueError("empty input")
            checksum = digest.hexdigest()
            key = idempotency_key or f"{meeting_id}:{checksum}:{config_version}"
            with self._connect() as db:
                db.begin_write()
                existing = db.execute("SELECT task_id FROM processing_tasks WHERE idempotency_key=?", (key,)).fetchone()
                if existing:
                    return existing[0]
                destination = self.storage_dir / "inputs" / f"{checksum}{suffix}"
                destination.parent.mkdir(parents=True, exist_ok=True)
                if not destination.exists():
                    os.replace(temp, destination)
                source_id = self._create_source(db, meeting_id, filename, suffix, checksum, "upload", content_version=config_version)
                return self._create_task(db, meeting_id, destination, "upload", key, source_id, asr_hotwords=asr_hotwords)
        finally:
            temp.unlink(missing_ok=True)

    def _create_source(self, db: sqlite3.Connection, meeting_id: str, filename: str, media_type: str, digest: str, method: str,
                       *, content_version: str = "source-v1") -> str:
        source_id = str(uuid.uuid4())
        insert = "INSERT IGNORE" if self.mysql_dsn else "INSERT OR IGNORE"
        db.execute(f"{insert} INTO processing_sources VALUES (?,?,?,?,?,?,?,?)",
                   (source_id, meeting_id, filename, media_type, digest, content_version, method, _now()))
        existing = db.execute("SELECT source_id FROM processing_sources WHERE meeting_id=? AND sha256=? AND content_version=?", (meeting_id, digest, content_version)).fetchone()
        return existing[0]

    def _create_task(self, db: sqlite3.Connection, meeting_id: str, path: Path, kind: str, key: Optional[str],
                     source_id: Optional[str] = None, *, asr_hotwords: str = "") -> str:
        task_id, now = str(uuid.uuid4()), _now()
        db.execute("INSERT INTO processing_tasks(task_id,meeting_id,status,stage,progress,input_path,input_kind,source_id,created_at,updated_at,idempotency_key,checkpoint_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (task_id, meeting_id, "queued", "queued", 0, str(path), kind, source_id, now, now, key,
                    json.dumps({"asr_hotwords": asr_hotwords}, ensure_ascii=False) if asr_hotwords else None))
        return task_id

    def enqueue_index(self, task_id: str):
        with self._connect() as db:
            self._enqueue_index(db, task_id)

    def _enqueue_index(self, db, task_id):
        insert = "INSERT IGNORE" if self.mysql_dsn else "INSERT OR IGNORE"
        db.execute(f"{insert} INTO index_jobs(task_id,updated_at) VALUES (?,?)", (task_id, _now()))

    def retry_failed_index(self, task_id):
        """Requeue only a failed indexing job, keeping the processed audio and notes."""
        with self._connect() as db:
            db.begin_write()
            db.execute("""UPDATE index_jobs SET status='queued',worker_id=NULL,lease_until=NULL,error=NULL,updated_at=?
                WHERE task_id=? AND status='failed' AND EXISTS (
                    SELECT 1 FROM processing_tasks WHERE task_id=? AND status='succeeded')""",
                       (_now(), task_id, task_id))
            row = db.execute("SELECT status FROM index_jobs WHERE task_id=?", (task_id,)).fetchone()
            return row[0] if row else None

    def claim_index(self, worker_id: str, lease_seconds: int = INDEX_LEASE) -> Optional[dict[str, Any]]:
        with self._connect() as db:
            db.begin_write()
            now = _now()
            row = db.execute("""SELECT j.* FROM index_jobs j
                JOIN processing_tasks t ON t.task_id=j.task_id
                WHERE (j.status='queued' OR (j.status='running' AND j.lease_until<=?))
                AND NOT EXISTS (
                    SELECT 1 FROM index_jobs other JOIN processing_tasks earlier ON earlier.task_id=other.task_id
                    WHERE earlier.meeting_id=t.meeting_id AND other.task_id<>j.task_id
                    AND (other.status='running' OR (j.status='queued' AND other.status='queued'
                         AND (earlier.created_at<t.created_at OR
                              (earlier.created_at=t.created_at AND other.task_id<j.task_id))))
                    AND (j.status='queued' OR earlier.created_at<t.created_at OR
                         (earlier.created_at=t.created_at AND other.task_id<j.task_id))
                )
                ORDER BY t.created_at,j.task_id LIMIT 1""", (now,)).fetchone()
            if not row:
                db.commit(); return None
            claimed = db.execute("""UPDATE index_jobs SET status='running',worker_id=?,lease_until=?,updated_at=?
                WHERE task_id=? AND (status='queued' OR (status='running' AND lease_until<=?))""",
                                 (worker_id, now + lease_seconds, now, row["task_id"], now))
            return dict(row) if claimed.rowcount == 1 else None

    def finish_index(self, task_id: str, worker_id: str):
        with self.index_lease(task_id, worker_id, complete=True):
            pass

    def renew_index(self, task_id, worker_id, lease_seconds=INDEX_LEASE):
        with self._connect() as db:
            now = _now()
            return db.execute("""UPDATE index_jobs SET lease_until=?
                WHERE task_id=? AND status='running' AND worker_id=? AND lease_until>?""",
                              (now + lease_seconds, task_id, worker_id, now)).rowcount == 1

    @contextmanager
    def index_lease(self, task_id, worker_id, *, complete=False, transaction=None):
        if transaction is not None:
            self._check_index_lease(transaction, task_id, worker_id)
            yield
            if complete:
                self._complete_index(transaction, task_id)
            return
        with self._connect() as db:
            db.begin_write()
            self._check_index_lease(db, task_id, worker_id)
            yield
            if complete:
                self._complete_index(db, task_id)

    @staticmethod
    def _check_index_lease(db, task_id, worker_id):
        now = _now()
        # Updating the row holds a write lock until publication commits.
        if db.execute("""UPDATE index_jobs SET updated_at=?
            WHERE task_id=? AND status='running' AND worker_id=? AND lease_until>?""",
                      (now, task_id, worker_id, now)).rowcount != 1:
            raise LeaseLost("index publication lease expired")

    @staticmethod
    def _complete_index(db, task_id):
        db.execute("""UPDATE index_jobs SET status='succeeded',lease_until=NULL,updated_at=?
            WHERE task_id=?""", (_now(), task_id))

    def fail_index(self, task_id: str, worker_id: str, error: str):
        with self._connect() as db:
            now = _now()
            db.execute("""UPDATE index_jobs SET status='failed',error=?,lease_until=NULL,updated_at=?
                WHERE task_id=? AND status='running' AND worker_id=? AND lease_until>?""",
                       (error[:2000], now, task_id, worker_id, now))

    def renew(self, task_id: str, worker_id: str, lease_seconds: int = 900) -> bool:
        with self._connect() as db:
            db.begin_write()
            now = _now()
            return db.execute(f"UPDATE processing_tasks SET lease_until=?,updated_at=? WHERE {TASK_LEASE_PREDICATE}",
                              (now + lease_seconds, now, task_id, worker_id, now)).rowcount == 1

    def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as db:
            row = db.execute(TASK_STATUS_SQL, (task_id,)).fetchone()
            if not row:
                return None
            result = dict(row)
            result["checkpoint"] = json.loads(result.pop("checkpoint_json") or "{}")
            return result

    def list_tasks(self, meeting_id: str, *, status=None, limit=50, cursor=None):
        sql, params, scope = task_page_query(meeting_id, status, limit, cursor)
        with self._connect() as db:
            rows = db.execute(sql, params).fetchall()
        return page_result(rows, limit, scope, items_key="tasks",
                           time_key="created_at", id_key="task_id")

    def list_recent_tasks(self, *, status=None, limit=20):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        if status is not None and status not in {"queued", "running", "succeeded", "failed"}:
            raise ValueError("invalid task status")
        sql = """SELECT t.task_id, t.meeting_id, t.status, t.stage, t.progress, t.error,
                        t.created_at, t.updated_at, j.status AS index_job_status
                 FROM processing_tasks t
                 LEFT JOIN index_jobs j ON t.task_id=j.task_id"""
        params: list[Any] = []
        if status is not None:
            sql += " WHERE t.status=?"
            params.append(status)
        sql += " ORDER BY t.updated_at DESC, t.task_id DESC LIMIT ?"
        params.append(limit)
        with self._connect() as db:
            rows = db.execute(sql, tuple(params)).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            idx = item.pop("index_job_status", None)
            if idx == "succeeded":
                item["index_status"] = "ready"
            elif idx in {"queued", "running", "failed"}:
                item["index_status"] = idx
            elif item["status"] == "succeeded":
                item["index_status"] = "pending"
            else:
                item["index_status"] = None
            items.append(item)
        return {"tasks": items, "next_cursor": None}

    def task_progress(self, task_id):
        with self._connect() as db:
            task = db.execute(
                """SELECT t.task_id,t.status,t.stage,t.progress,j.status AS index_job_status
                   FROM processing_tasks t LEFT JOIN index_jobs j ON t.task_id=j.task_id
                   WHERE t.task_id=?""", (task_id,),
            ).fetchone()
        if task is None:
            return None, None
        index_status = task["index_job_status"]
        if index_status == "succeeded" or (index_status is None and task["status"] == "succeeded"):
            index_status = "ready"
        return task, index_status

    def claim(self, worker_id: str, lease_seconds: int = 900) -> Optional[dict[str, Any]]:
        with self._connect() as db:
            db.begin_write()
            now = _now()
            candidates = db.execute("SELECT * FROM processing_tasks WHERE status='queued' OR (status='running' AND lease_until<=?) ORDER BY created_at", (now,)).fetchall()
            row = next((r for r in candidates if r["status"] == "queued" or not pid_alive(r["worker_pid"])), None)
            if not row:
                db.commit(); return None
            db.execute("UPDATE processing_tasks SET status='running',worker_id=?,worker_pid=?,lease_until=?,attempts=attempts+1,updated_at=? WHERE task_id=?",
                       (worker_id, os.getpid(), now + lease_seconds, now, row["task_id"]))
            db.commit()
            return dict(db.execute("SELECT * FROM processing_tasks WHERE task_id=?", (row["task_id"],)).fetchone())

    def update(self, task_id: str, *, stage: str, progress: int, checkpoint: Optional[dict[str, Any]] = None, worker_id: str):
        payload = json.dumps(checkpoint or {}, ensure_ascii=False)
        with self._connect() as db:
            db.begin_write()
            now = _now()
            params = (stage, max(0, min(100, progress)), payload, now, task_id, worker_id, now)
            if db.execute(f"UPDATE processing_tasks SET stage=?,progress=?,checkpoint_json=?,updated_at=? WHERE {TASK_LEASE_PREDICATE}", params).rowcount != 1:
                raise LeaseLost("task lease expired or ownership changed")

    def finish(self, task_id: str, result: dict[str, Any], worker_id: str):
        path = self.storage_dir / "results" / f"{task_id}-{uuid.uuid4()}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)
        with self._connect() as db:
            db.begin_write()
            now = _now()
            updated = db.execute(f"""UPDATE processing_tasks SET status='succeeded',stage='done',progress=100,
                result_path=?,error=NULL,lease_until=NULL,updated_at=? WHERE {TASK_LEASE_PREDICATE}""",
                                 (str(path), now, task_id, worker_id, now))
            if updated.rowcount != 1:
                path.unlink(missing_ok=True)
                raise LeaseLost("task lease expired or ownership changed before completion")
            if result.get("index_status") == "pending":
                self._enqueue_index(db, task_id)
            db.commit()

    def fail(self, task_id: str, error: str, worker_id: str, *, retryable: bool = True):
        with self._connect() as db:
            db.begin_write()
            now = _now()
            return db.execute(f"""UPDATE processing_tasks SET
                status=CASE WHEN ? AND attempts<max_attempts THEN 'queued' ELSE 'failed' END,
                stage=CASE WHEN ? AND attempts<max_attempts THEN 'retry_waiting' ELSE 'failed' END,
                error=?,lease_until=NULL,updated_at=? WHERE {TASK_LEASE_PREDICATE}""",
                              (retryable, retryable, error[:2000], now, task_id, worker_id, now)).rowcount == 1


class MaterialProcessor:
    """Default single-worker processor with injectable ASR, summary and index hooks."""

    def __init__(self, store: TaskStore, *, transcriber: Optional[Callable[[str], Any]] = None,
                 summarizer: Optional[Callable[[str], str]] = None,
                 indexer: Optional[Callable[..., Any]] = None, segment_seconds: int = SEGMENT_SECONDS,
                 segmenter: Optional[Callable[[Path, Path, int, float], list[dict[str, Any]]]] = None,
                 asr_config_version: str = ASR_CONFIG_VERSION, minutes_client=None):
        self.minutes_client = minutes_client
        self.highlight_model = None
        self.store, self.transcriber, self.summarizer, self.indexer = store, transcriber, summarizer, indexer
        if segment_seconds <= 2 * SEGMENT_OVERLAP_SECONDS:
            raise ValueError("segment_seconds must exceed twice the overlap")
        self.segment_seconds, self.segmenter = segment_seconds, segmenter
        self.asr_config_version = asr_config_version
        self.speaker_clusterer = None
        self.overlap_detector = None

    def prepare_audio(self):
        if not self.transcriber:
            model_dir = Path(os.getenv("CONFERENCE_ASR_MODEL_DIR", "whisper-large-v3"))
            if not (model_dir / "model.bin").is_file():
                raise PermanentProcessingError("local ASR model missing; set CONFERENCE_ASR_MODEL_DIR to an installed model directory (no automatic download)")
            from .audio_speakers import WhisperTranscriber
            self.transcriber = WhisperTranscriber(model_dir, os.getenv("CONFERENCE_ASR_DEVICE", "auto"))
            self._local_asr = True

    def _audio(self, path: Path, *, asr_hotwords=""):
        self.prepare_audio()
        if asr_hotwords and self._local_asr:
            return self.transcriber(str(path), extra_hotwords=asr_hotwords)
        return self.transcriber(str(path))

    def _make_audio_plan(self, path: Path, task_id: str, work_dir: Path) -> list[dict[str, Any]]:
        if self.segmenter:
            return self.segmenter(path, work_dir, self.segment_seconds, SEGMENT_OVERLAP_SECONDS)
        return make_plan(path, work_dir, self.segment_seconds, SEGMENT_OVERLAP_SECONDS)

    def _extract_video(self, path: Path) -> Path:
        ffmpeg = media_tool("ffmpeg")
        target = path.with_suffix(".extracted.wav")
        completed = subprocess.run([ffmpeg, "-y", "-i", str(path), "-vn", "-acodec", "pcm_s16le", str(target)], capture_output=True, text=True)
        if completed.returncode or not target.exists() or target.stat().st_size == 0:
            raise RuntimeError("video has no readable audio track")
        return target

    def process(self, task: dict[str, Any]):
        started = time.perf_counter()
        last_phase = started
        timings = {}
        usage_snapshot = getattr(self.minutes_client, "usage_snapshot", None)
        before_usage = usage_snapshot() if callable(usage_snapshot) else None

        def finish_phase(name):
            nonlocal last_phase
            now = time.perf_counter()
            timings[name] = round(now - last_phase, 3)
            last_phase = now

        task_id, path, meeting_id = task["task_id"], Path(task["input_path"]), task["meeting_id"]
        suffix = path.suffix.lower()
        checkpoint = task.get("checkpoint") or json.loads(task.get("checkpoint_json") or "{}")
        self.store.update(task_id, stage="reading", progress=5, checkpoint=checkpoint, worker_id=task.get("worker_id"))
        if not path.exists() or path.stat().st_size == 0:
            raise ValueError("input file is missing or empty")
        source = path
        if suffix in VIDEO:
            media_tool("ffmpeg")
            media_tool("ffprobe")
        checkpoint = task.get("checkpoint") or json.loads(task.get("checkpoint_json") or "{}")
        asr_hotwords = checkpoint.get("asr_hotwords", "")
        input_sha = _sha256(path)
        reusable = (checkpoint.get("segments") and
                    checkpoint.get("config", {}).get("input_sha256") == input_sha and
                    checkpoint.get("config", {}).get("processor_version") == "processing-v2" and
                    checkpoint.get("config", {}).get("asr_config") == self.asr_config_version and
                    suffix in TEXT)
        if reusable:
            segments = checkpoint["segments"]
        elif suffix in TEXT:
            raw = path.read_text(encoding="utf-8-sig")
            segments = [{"text": line, "line_start": i, "line_end": i} for i, line in enumerate(raw.splitlines(), 1) if line.strip()]
            finish_phase("reading")
        else:
            config = {"processor_version": "processing-v2", "input_sha256": input_sha,
                      "asr_config": self.asr_config_version, "strategy": SEGMENT_STRATEGY_VERSION,
                      "segment_seconds": self.segment_seconds, "overlap_seconds": SEGMENT_OVERLAP_SECONDS}
            if asr_hotwords:
                config["upload_hotwords_sha256"] = hashlib.sha256(asr_hotwords.encode("utf-8")).hexdigest()
            if self.transcriber is None or getattr(self, "_local_asr", False):
                from .audio_speakers import (ASR_VERSION, GAP_RECOVERY_VERSION, OVERLAP_RECOVERY_VERSION,
                                             asr_options, gap_recovery_paths, overlap_model_path, speaker_model_path)
                self._local_asr = True
                model_dir = Path(os.getenv("CONFERENCE_ASR_MODEL_DIR", "whisper-large-v3")).resolve()
                config["model"] = str(model_dir)
                config["device"] = os.getenv("CONFERENCE_ASR_DEVICE", "auto")
                config["decoder"] = ASR_VERSION
                language, hotwords, batch_size = asr_options()
                config["decoder_options"] = {"language": language, "batch_size": batch_size,
                                             "hotwords_sha256": hashlib.sha256(hotwords.encode("utf-8")).hexdigest()}
                config["model_files"] = [[p.name, p.stat().st_size, p.stat().st_mtime_ns] for p in sorted(model_dir.glob("*")) if p.is_file()]
                gap_paths = gap_recovery_paths()
                if gap_paths:
                    config["gap_recovery"] = {"version": GAP_RECOVERY_VERSION, "files": [
                        [str(p), p.stat().st_size, p.stat().st_mtime_ns] for p in gap_paths]}
                    overlap_model = overlap_model_path()
                    if overlap_model:
                        config["overlap_recovery"] = [OVERLAP_RECOVERY_VERSION, str(overlap_model),
                                                      overlap_model.stat().st_size, overlap_model.stat().st_mtime_ns]
                speaker_model = speaker_model_path()
                if speaker_model:
                    if not speaker_model.is_file():
                        raise PermanentProcessingError("configured WeSpeaker ONNX file is missing")
                    config["speaker_model"] = [str(speaker_model), speaker_model.stat().st_size,
                                               speaker_model.stat().st_mtime_ns]
            if (checkpoint.get("plan") and checkpoint.get("config") == config):
                plan = checkpoint["plan"]
            else:
                plan = self._make_audio_plan(source, task_id, self.store.storage_dir / "segments" / task_id)
                checkpoint = {"config": config, "plan": plan, "completed": {}, "asr_hotwords": asr_hotwords}
                self.store.update(task_id, stage="transcribing", progress=25, checkpoint=checkpoint, worker_id=task.get("worker_id"))
            checkpoint.setdefault("completed", {})
            finish_phase("prepare_audio")
            for position, item in enumerate(plan):
                sid = item["segment_id"]
                if sid in checkpoint["completed"]:
                    continue
                clip = Path(item["path"]) if self.segmenter else extract_segment(source, item)
                output = self._audio(clip, asr_hotwords=asr_hotwords) if asr_hotwords else self._audio(clip)
                output = output if isinstance(output, list) else [{"text": str(output)}]
                segment_rows = []
                for row in output:
                    local_start = float(row.get("start", row.get("start_time", 0.0)))
                    local_end = float(row.get("end", row.get("end_time", local_start)))
                    if local_end < local_start or local_start < 0:
                        raise ValueError("invalid ASR time range")
                    absolute_start = item["decode_start"] + local_start
                    absolute_end = min(item.get("decode_end", item["end"]), item["decode_start"] + local_end)
                    midpoint = (absolute_start + absolute_end) / 2
                    # Assign overlap utterances to one half-open core interval.
                    if not item["start"] <= midpoint < item["end"]:
                        continue
                    segment_rows.append({"start": absolute_start,
                                         "end": absolute_end,
                                         "text": str(row.get("text", "")).strip(),
                                         "segment_id": sid, "speaker_id": sid + ":" + str(row.get("speaker_id", "Unknown"))})
                    if row.get("recovered_from_gap"):
                        segment_rows[-1]["recovered_from_gap"] = True
                    if row.get("asr_original_text") is not None:
                        segment_rows[-1]["asr_original_text"] = row["asr_original_text"]
                checkpoint["completed"][sid] = segment_rows
                progress = 25 + int(35 * len(checkpoint["completed"]) / max(1, len(plan)))
                self.store.update(task_id, stage="transcribing", progress=progress, checkpoint=checkpoint, worker_id=task.get("worker_id"))
                if not self.segmenter:
                    clip.unlink(missing_ok=True)
            segments = [row for item in plan for row in checkpoint["completed"].get(item["segment_id"], [])]
            finish_phase("transcription")
            if config.get("gap_recovery"):
                from .audio_speakers import reconcile_gap_rows, recover_short_gaps
                self.prepare_audio()
                recognize = self.transcriber.gap_recovery.recognize
                if any(row.get("recovered_from_gap") for row in segments):
                    segments = reconcile_gap_rows(source, segments, recognize)
                segments = recover_short_gaps(source, segments, recognize, self.transcriber.verify_audio,
                                              duration=plan[-1]["end"])
                from .asr_review import recover_contextual_closures
                if self.minutes_client is not None:
                    from .asr_review import review_contextual_terms
                    try:
                        segments = review_contextual_terms(source, segments, recognize, self.minutes_client,
                                                           self.transcriber.verify_audio, hotwords=asr_hotwords)
                    except Exception as exc:
                        logger.warning("Contextual term review unavailable (%s)", type(exc).__name__)
                try:
                    segments = recover_contextual_closures(source, segments, recognize, self.transcriber.verify_audio)
                except Exception as exc:
                    logger.warning("Closure speech review unavailable (%s)", type(exc).__name__)
            finish_phase("speech_review")
            if config.get("speaker_model"):
                from .audio_speakers import SpeakerClusterer
                self.store.update(task_id, stage="identifying_speakers", progress=61,
                                  checkpoint=checkpoint, worker_id=task.get("worker_id"))
                if self.speaker_clusterer is None:
                    self.speaker_clusterer = SpeakerClusterer(speaker_model)
                segments = self.speaker_clusterer.label(source, segments)
            finish_phase("speaker_identification")
            if config.get("overlap_recovery"):
                from .audio_speakers import OverlapDetector, recover_overlap_confirmations
                try:
                    if self.overlap_detector is None:
                        self.overlap_detector = OverlapDetector(overlap_model)
                    segments = recover_overlap_confirmations(source, segments, self.overlap_detector, recognize,
                                                              self.transcriber.verify_audio)
                except Exception as exc:
                    logger.warning("Overlap confirmation recovery unavailable (%s)", type(exc).__name__)
            finish_phase("overlap_review")
        text = "\n".join(str(x.get("text", "")).strip() for x in segments if str(x.get("text", "")).strip())
        if not text:
            raise ValueError("transcription or text parsing produced no content")
        config = {"processor_version": "processing-v2", "input_sha256": input_sha, "suffix": suffix,
                  "asr_config": self.asr_config_version}
        self.store.update(task_id, stage="summarizing", progress=65,
                          checkpoint=checkpoint if suffix not in TEXT else {"segments": segments, "config": config}, worker_id=task.get("worker_id"))
        sections = None
        coverage = {}
        if self.minutes_client is not None and not self.summarizer:
            from .minutes import summarize
            sections = summarize(self.minutes_client, segments, coverage=coverage)
        summary_kind = "ai" if sections else ("custom" if self.summarizer else "extract")
        if not sections and not self.summarizer and os.getenv("CONFERENCE_LOCAL_HIGHLIGHTS") == "1":
            try:
                from .minutes import local_highlights
                from .vectors import OnnxBGEEmbedding
                if self.highlight_model is None:
                    self.highlight_model = OnnxBGEEmbedding(local_files_only=True)
                sections = local_highlights(segments, self.highlight_model)
                if sections:
                    summary_kind = "highlights"
            except Exception as exc:
                logger.warning("Local highlights unavailable (%s)", type(exc).__name__)
        from .minutes import format_notes
        excerpt = "" if sections else (self.summarizer(text) if self.summarizer else local_summary(text))
        finish_phase("minutes")
        result = {"meeting_id": meeting_id, "source": {"path": str(path), "source_type": "transcript" if suffix not in TEXT else "text"},
                  "transcription_status": "ready", "summary_status": "ready", "index_status": "pending",
                  "transcript": text, "segments": segments,
                  "transcription_device": getattr(self.transcriber, "device", None) if suffix not in TEXT else None,
                  "processing_timings_seconds": timings,
                  **format_notes(sections, segments, summary_kind, excerpt, coverage)}
        if isinstance(before_usage, dict):
            after_usage = usage_snapshot()
            result["model_usage"] = {key: after_usage[key] - before_usage[key] for key in before_usage}
        if self.indexer:
            self.store.update(task_id, stage="indexing", progress=85, checkpoint=checkpoint, worker_id=task.get("worker_id"))
            try:
                self.indexer(meeting_id, text, segments, result["summary"])
            except TypeError:
                self.indexer(meeting_id, text, segments)
            result["index_status"] = "ready"
            finish_phase("indexing")
        timings["total_worker"] = round(time.perf_counter() - started, 3)
        return result


def run_worker(store: TaskStore, processor: MaterialProcessor, *, worker_id: Optional[str] = None, once: bool = False, poll_seconds: float = 1.0, lease_seconds: float = 900, heartbeat_seconds: Optional[float] = None):
    worker_id = worker_id or f"worker-{uuid.uuid4()}"
    from .worker_lock import WorkerLock
    lock = WorkerLock(store.storage_dir / "worker.lock")
    lock.acquire()
    try:
        delay = 1
        while True:
            try:
                task = store.claim(worker_id, lease_seconds)
            except Exception as exc:
                if once or not store.mysql_dsn:
                    raise
                from pymysql.err import OperationalError
                if not isinstance(exc, (OperationalError, TimeoutError)):
                    raise
                logger.warning("Task queue unavailable; retrying in %s seconds", delay)
                time.sleep(delay)
                delay = min(30, delay * 2)
                continue
            delay = 1
            if not task:
                if once: return False
                time.sleep(poll_seconds); continue
            stop_heartbeat = threading.Event()
            def heartbeat():
                while not stop_heartbeat.wait(heartbeat_seconds or min(30, lease_seconds / 3)):
                    try:
                        if not store.renew(task["task_id"], worker_id, lease_seconds):
                            return
                    except Exception:
                        logger.exception("task lease renewal failed")
                        return
            thread = threading.Thread(target=heartbeat, daemon=True)
            thread.start()
            started = _now()
            try:
                store.finish(task["task_id"], processor.process(task), worker_id)
                logger.info("processing task=%s stage=done duration_ms=%d", task["task_id"], int((_now() - started) * 1000))
            except LeaseLost:
                logger.info("processing task=%s lost its lease", task["task_id"])
                raise
            except Exception as exc:
                if store.fail(task["task_id"], f"{type(exc).__name__}: {exc}", worker_id,
                              retryable=not isinstance(exc, PermanentProcessingError)):
                    logger.warning("processing task=%s stage=failed duration_ms=%d error=%s", task["task_id"], int((_now() - started) * 1000), type(exc).__name__)
                else:
                    logger.info("processing task=%s lost its lease", task["task_id"])
                    raise LeaseLost("task lease expired before failure could be recorded") from exc
            finally:
                stop_heartbeat.set()
                thread.join(timeout=1)
            if once: return True
    finally:
        lock.release()


__all__ = ["TaskStore", "MaterialProcessor", "run_worker", "SUPPORTED", "local_summary"]
