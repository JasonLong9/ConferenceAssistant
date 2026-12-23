"""Meeting metadata and snapshot retrieval with SQLite or MySQL persistence."""

import hashlib
import logging
import re
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
from pathlib import Path

from .chunks import MeetingChunk, digest
from .bm25 import BM25Index
from .hybrid import rrf_fuse
from .reranker import rerank
from .observability import record_rag_search, start_span
from .sql_queries import MEETING_INDEXES, meeting_page_query, page_result

RETRIEVAL_MODES = ("vector", "bm25", "hybrid", "rerank")
SERVICE_RETRIEVAL_MODES = (*RETRIEVAL_MODES, "adaptive")
logger = logging.getLogger(__name__)
BM25_CACHE_SCOPES = 8
BM25_CACHE_MAX_CHUNKS = 5000


class RagService:
    def __init__(self, db_path, index, *, search_cache=None, retrieval="vector", reranker=None,
                 mysql_dsn=None):
        if retrieval not in SERVICE_RETRIEVAL_MODES or (retrieval == "rerank" and reranker is None):
            raise ValueError("invalid retrieval mode or missing reranker")
        self.index = index
        self.search_cache = search_cache
        self.retrieval = retrieval
        self.reranker = reranker
        self._rerank_local = threading.local()
        self._bm25_cache = OrderedDict()
        self._bm25_builds = {}
        self._bm25_lock = threading.Lock()
        self.lock = threading.RLock()
        self.mysql = bool(mysql_dsn)
        if self.mysql:
            from .mysql_rag import MySQLRagDatabase
            self.db = MySQLRagDatabase(mysql_dsn)
        else:
            self.db = self._open_sqlite(db_path)
        try:
            self._configure_index()
        except Exception:
            self.db.close()
            raise

    @staticmethod
    def _open_sqlite(db_path):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(db_path), check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS meetings (
                meeting_id TEXT PRIMARY KEY, meeting_name TEXT NOT NULL,
                ready_version TEXT, pending_version TEXT, status TEXT NOT NULL,
                error TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS chunks (
                chunk_id TEXT PRIMARY KEY, meeting_id TEXT NOT NULL,
                meeting_name TEXT NOT NULL, content TEXT NOT NULL,
                source_type TEXT NOT NULL, chunk_index INTEGER NOT NULL,
                source_version TEXT NOT NULL, speaker_id TEXT,
                start_time REAL, end_time REAL, snapshot TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE INDEX IF NOT EXISTS chunk_snapshot ON chunks(snapshot);
        """)
        for sql in MEETING_INDEXES:
            db.execute(sql)
        return db

    def _configure_index(self):
        backend = getattr(self.index, "name", "local")
        with self.db:
            for name, value in (("index_backend", backend), ("embedding", self.index.identity)):
                self._insert_setting(name, value)
                stored = self.db.execute("SELECT value FROM settings WHERE `key`=?", (name,)).fetchone()
                if stored[0] != value:
                    raise ValueError(f"{name} changed: use a separate metadata store and reingest")
            if self.search_cache is not None:
                self._insert_setting("search_cache_dataset", uuid.uuid4().hex)
                self.cache_dataset = self.db.execute(
                    "SELECT value FROM settings WHERE `key`='search_cache_dataset'"
                ).fetchone()[0]

    def _insert_setting(self, name, value):
        if self.mysql:
            sql = "INSERT INTO settings VALUES (?,?) ON DUPLICATE KEY UPDATE value=settings.value"
        else:
            sql = "INSERT OR IGNORE INTO settings VALUES (?,?)"
        self.db.execute(sql, (name, value))

    def close(self):
        try:
            self.db.close()
        finally:
            if hasattr(self.index, "close"):
                self.index.close()

    def list_meetings(self, *, limit=50, cursor=None, query=None):
        sql, params, scope = meeting_page_query(limit, cursor, mysql=self.mysql, query=query)
        with self.lock:
            rows = self.db.execute(sql, params).fetchall()
        if self.mysql:
            rows = [dict(row, updated_at=row["updated_at"].isoformat(sep=" ", timespec="microseconds"))
                    for row in rows]
        return page_result(rows, limit, scope, items_key="meetings",
                           time_key="updated_at", id_key="meeting_id")

    @contextmanager
    def _meeting_write(self, meeting_id):
        with self.lock:
            if not self.mysql:
                yield
                return
            from .mysql_tasks import MySQLTaskConnection
            key = "meeting_" + hashlib.sha256((self.index.identity + ":" + meeting_id).encode()).hexdigest()[:56]
            with MySQLTaskConnection(self.db.dsn) as db:
                if db.execute("SELECT GET_LOCK(?, 10)", (key,)).fetchone()[0] != 1:
                    raise TimeoutError("meeting is being updated")
                yield

    def ingest_chunks(self, chunks, *, index_lease=None):
        chunks = list(chunks)
        if not chunks:
            raise ValueError("cannot ingest empty meeting; use delete_meeting")
        first = chunks[0]
        if (len({c.chunk_id for c in chunks}) != len(chunks)
                or any((c.meeting_id, c.meeting_name, c.source_version) !=
                       (first.meeting_id, first.meeting_name, first.source_version) for c in chunks)):
            raise ValueError("ingest one complete meeting version with unique IDs")
        for c in chunks:
            if not c.content.strip() or c.source_type not in ("transcript", "minutes"):
                raise ValueError("invalid chunk")
            if c.source_type == "minutes" and any(v is not None for v in (c.start_time, c.end_time, c.speaker_id)):
                raise ValueError("minutes cannot have fabricated timestamps or speakers")
            if c.source_type == "transcript":
                import math
                if (not c.speaker_id or c.start_time is None or c.end_time is None
                        or not math.isfinite(c.start_time) or not math.isfinite(c.end_time)
                        or c.start_time < 0 or c.end_time < c.start_time):
                    raise ValueError("invalid transcript provenance")
        snapshot = digest([first.meeting_id, first.source_version])
        guard = index_lease or (lambda **_: nullcontext())
        with self._meeting_write(first.meeting_id):
            existing = self.db.execute("SELECT * FROM chunks WHERE snapshot=?", (snapshot,)).fetchall()
            fields = tuple(MeetingChunk.__dataclass_fields__)
            if existing and {tuple(r[k] for k in fields) for r in existing} != {tuple(asdict(c)[k] for k in fields) for c in chunks}:
                raise ValueError("same version has different chunks; rebuild with a new source_version")
            with guard(), self.db:
                params = (first.meeting_id, first.meeting_name, snapshot)
                if self.mysql:
                    self.db.execute("""INSERT INTO meetings(meeting_id,meeting_name,pending_version,status)
                        VALUES (?,?,?,'indexing') ON DUPLICATE KEY UPDATE
                        pending_version=?,status='indexing',error=NULL""", (*params, snapshot))
                else:
                    self.db.execute("""INSERT INTO meetings(meeting_id,meeting_name,pending_version,status)
                        VALUES (?,?,?,'indexing') ON CONFLICT(meeting_id) DO UPDATE SET
                        pending_version=excluded.pending_version,status='indexing',error=NULL,
                        updated_at=CURRENT_TIMESTAMP""", params)
                for c in chunks:
                    d = asdict(c)
                    d["snapshot"] = snapshot
                    columns = ",".join(d)
                    values = ",".join("?" for _ in d)
                    if self.mysql:
                        sql = f"INSERT INTO chunks ({columns}) VALUES ({values}) ON DUPLICATE KEY UPDATE chunk_id=chunks.chunk_id"
                    else:
                        sql = f"INSERT OR IGNORE INTO chunks ({columns}) VALUES ({values})"
                    self.db.execute(sql, tuple(d.values()))
            try:
                self.index.upsert(chunks, snapshot)
                self.index.verify(chunks, snapshot)
            except Exception as exc:
                with guard(), self.db:
                    self.db.execute("UPDATE meetings SET status='failed',error=? WHERE meeting_id=?",
                                    (type(exc).__name__, first.meeting_id))
                raise
            if self.mysql:
                # The API uses one MySQL database for metadata and processing.
                # Commit visibility and completion in the same transaction.
                with self.db, guard(complete=True, transaction=self.db):
                    self._publish_snapshot(first, snapshot)
            else:
                with guard(complete=True), self.db:
                    self._publish_snapshot(first, snapshot)
            try:
                self._cleanup(first.meeting_id, snapshot)
            except Exception:
                logger.exception("published meeting snapshot; old index cleanup will be retried on the next update")
            return len(chunks)

    def _publish_snapshot(self, first, snapshot):
        timestamp = "CURRENT_TIMESTAMP(6)" if self.mysql else "CURRENT_TIMESTAMP"
        self.db.execute(f"""UPDATE meetings SET ready_version=?, pending_version=NULL,
            meeting_name=?, status='ready',error=NULL,updated_at={timestamp} WHERE meeting_id=?""",
                        (snapshot, first.meeting_name, first.meeting_id))

    def _cleanup(self, meeting_id, keep=None):
        rows = self.db.execute("SELECT chunk_id FROM chunks WHERE meeting_id=? AND snapshot!=?",
                               (meeting_id, keep or "")).fetchall()
        ids = [r[0] for r in rows]
        if ids:
            self.index.delete(ids)
            with self.db:
                self.db.executemany("DELETE FROM chunks WHERE chunk_id=?", [(i,) for i in ids])

    def rename_meeting(self, meeting_id, meeting_name):
        name = (meeting_name or "").strip()
        if not name or len(name) > 200:
            raise ValueError("meeting_name must be between 1 and 200 characters")
        timestamp = "CURRENT_TIMESTAMP(6)" if self.mysql else "CURRENT_TIMESTAMP"
        with self._meeting_write(meeting_id):
            with self.db:
                updated = self.db.execute(
                    f"UPDATE meetings SET meeting_name=?, updated_at={timestamp} WHERE meeting_id=? AND ready_version IS NOT NULL",
                    (name, meeting_id),
                )
                if not updated.rowcount:
                    raise KeyError("meeting not found")
                self.db.execute("UPDATE chunks SET meeting_name=? WHERE meeting_id=?", (name, meeting_id))
            row = self.db.execute(
                "SELECT meeting_id, meeting_name, status, updated_at FROM meetings WHERE meeting_id=?",
                (meeting_id,),
            ).fetchone()
            item = dict(row)
            if self.mysql and hasattr(item.get("updated_at"), "isoformat"):
                item["updated_at"] = item["updated_at"].isoformat(sep=" ", timespec="microseconds")
            return item

    def delete_meeting(self, meeting_id):
        with self._meeting_write(meeting_id):
            existing = self.db.execute("SELECT 1 FROM meetings WHERE meeting_id=?", (meeting_id,)).fetchone()
            if not existing:
                return False
            # Remove visibility first; retry can finish vector cleanup after failure.
            with self.db:
                self.db.execute("UPDATE meetings SET ready_version=NULL,status='deleting' WHERE meeting_id=?", (meeting_id,))
            self._cleanup(meeting_id)
            with self.db:
                self.db.execute("DELETE FROM meetings WHERE meeting_id=?", (meeting_id,))
            return True

    def search(self, query, meeting_id=None, top_k=5, *, allowed_meeting_ids=None, mode=None):
        """Search ready content. Permission scope, when supplied, comes from server authorization."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be nonempty")
        if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 100:
            raise ValueError("top_k must be between 1 and 100")
        if meeting_id is not None and (not isinstance(meeting_id, str) or not meeting_id.strip()):
            raise ValueError("invalid meeting_id")
        if isinstance(allowed_meeting_ids, (str, bytes)):
            raise ValueError("allowed_meeting_ids must be a collection of meeting IDs")
        permissions = None if allowed_meeting_ids is None else frozenset(allowed_meeting_ids)
        if permissions is not None and any(not isinstance(item, str) or not item.strip() for item in permissions):
            raise ValueError("invalid allowed_meeting_ids")
        mode = self.retrieval if mode is None else mode
        if mode == "adaptive":
            mode = "hybrid"
        if mode not in RETRIEVAL_MODES or (mode == "rerank" and self.reranker is None):
            raise ValueError("invalid retrieval mode or missing reranker")
        # SQLite uses a shared connection. MySQL reads use separate connections
        # and verify that the published versions did not change during retrieval.
        with nullcontext() if self.mysql else self.lock:
            started = time.perf_counter()
            with start_span("rag.search", {"rag.mode": mode, "rag.top_k": top_k}):
                for _ in range(2 if self.mysql else 1):
                    snapshots = self._ready_snapshots(meeting_id, permissions)
                    if not snapshots:
                        record_rag_search(mode, time.perf_counter() - started)
                        return []
                    results = self._search_snapshot(query, meeting_id, top_k, snapshots, permissions, mode)
                    if not self.mysql or snapshots == self._ready_snapshots(meeting_id, permissions):
                        if results is None:
                            raise RuntimeError("index mismatch; reingest meeting")
                        rerank_sec = getattr(self._rerank_local, "seconds", 0.0) if mode == "rerank" else 0.0
                        record_rag_search(mode, time.perf_counter() - started,
                                          reranked=(mode == "rerank"), rerank_seconds=rerank_sec)
                        return results
        raise RuntimeError("meeting index changed during retrieval; retry the query")

    def _ready_snapshots(self, meeting_id, permissions):
        if meeting_id is not None:
            if permissions is not None and meeting_id not in permissions:
                raise KeyError("meeting not found")
            row = self.db.execute("SELECT ready_version FROM meetings WHERE meeting_id=?", (meeting_id,)).fetchone()
            if row is None:
                raise KeyError("meeting not found")
            return (row[0],) if row[0] is not None else ()
        return tuple(sorted(row["ready_version"] for row in self.db.execute(
            "SELECT meeting_id, ready_version FROM meetings WHERE ready_version IS NOT NULL"
        ) if permissions is None or row["meeting_id"] in permissions))

    def _keyword_index(self, snapshots):
        with self._bm25_lock:
            cached = self._bm25_cache.get(snapshots)
            if cached is not None:
                self._bm25_cache.move_to_end(snapshots)
                return cached
            pending = self._bm25_builds.get(snapshots)
            if pending is None:
                build = Future()
                self._bm25_builds[snapshots] = build
        if pending is not None:
            return pending.result()
        try:
            placeholders = ",".join("?" for _ in snapshots)
            rows = self.db.execute(f"SELECT * FROM chunks WHERE snapshot IN ({placeholders})", snapshots)
            index = BM25Index([{k: row[k] for k in MeetingChunk.__dataclass_fields__} for row in rows])
            with self._bm25_lock:
                if len(index.chunks) <= BM25_CACHE_MAX_CHUNKS:
                    self._bm25_cache[snapshots] = index
                    if len(self._bm25_cache) > BM25_CACHE_SCOPES:
                        self._bm25_cache.popitem(last=False)
                build.set_result(index)
            return index
        except BaseException as exc:
            build.set_exception(exc)
            raise
        finally:
            with self._bm25_lock:
                del self._bm25_builds[snapshots]

    def _search_snapshot(self, query, meeting_id, top_k, snapshots, permissions, mode):
        if mode == "vector":
            return self._vector_search(query, meeting_id, top_k, snapshots, permissions)
        keyword = self._keyword_index(snapshots)
        depth = top_k if mode == "bm25" else min(100, max(12, 2 * top_k))
        lexical = [row for row in keyword.search(query, top_k=depth) if row["bm25_score"] > 0]
        if mode == "bm25":
            return [dict(keyword.by_id[row["chunk_id"]], score=row["bm25_score"],
                         score_type="bm25", retrieval_method=mode) for row in lexical]
        vector = self._vector_search(query, meeting_id, depth, snapshots, permissions)
        if vector is None or any(row["chunk_id"] not in keyword.by_id for row in vector):
            return None
        fused = rrf_fuse([dict(row, distance=row["score"]) for row in vector], lexical, keyword.chunks)
        if mode == "rerank":
            rr_started = time.perf_counter()
            with start_span("rag.rerank", {"rag.candidates": min(depth, len(fused))}):
                fused = rerank(query, fused[:depth], self.reranker)
            self._rerank_local.seconds = time.perf_counter() - rr_started
        score_type = "reranker_score" if mode == "rerank" else "rrf_score"
        return [dict(keyword.by_id[row["chunk_id"]], score=row[score_type],
                     score_type=score_type, retrieval_method=mode) for row in fused[:top_k]]

    def probe_index(self, query, meeting_id):
        return self.search(query, meeting_id, 1, mode="vector")

    def _vector_search(self, query, meeting_id, top_k, snapshots, permissions):
        cache = self.search_cache
        if cache is not None:
            key = cache.key(self.cache_dataset, self.index.identity, query, meeting_id,
                            top_k, snapshots, permissions)
            ranked = cache.get(key, top_k)
            if ranked is not None:
                results = self._search_results(ranked, snapshots)
                if results is not None:
                    return results
        placeholders = ",".join("?" for _ in snapshots)
        count = self.db.execute(f"SELECT COUNT(*) FROM chunks WHERE snapshot IN ({placeholders})", snapshots).fetchone()[0]
        if not count:
            return []
        ranked = list(self.index.search(query, list(snapshots), min(top_k, count)))
        results = self._search_results(ranked, snapshots)
        if results is None:
            return None
        if cache is not None:
            cache.put(key, [(chunk_id, float(distance)) for chunk_id, distance in ranked])
        return results

    def _search_results(self, ranked, snapshots):
        if not ranked:
            return []
        ids = [chunk_id for chunk_id, _ in ranked]
        placeholders = ",".join("?" for _ in ids)
        by_id = {row["chunk_id"]: row for row in self.db.execute(
            f"SELECT * FROM chunks WHERE chunk_id IN ({placeholders})", ids
        )}
        allowed = set(snapshots)
        results = []
        for chunk_id, distance in ranked:
            row = by_id.get(chunk_id)
            if row is None or row["snapshot"] not in allowed:
                return None
            result = {k: row[k] for k in MeetingChunk.__dataclass_fields__}
            result.update(score=float(distance), score_type="cosine_distance", retrieval_method="vector")
            results.append(result)
        return results

    def answer(self, question, meeting_id=None, top_k=5, generator=None):
        docs = self.search(question, meeting_id, top_k)
        if not docs:
            return dict(answer="资料不足，当前没有可用证据。", sources=[], mode="empty")
        # The model only receives IDs and evidence text. Provenance comes from the metadata store.
        evidence = "\n\n".join(f"[S{i}] {d['content']}" for i, d in enumerate(docs, 1))
        if generator:
            answer = generator(question, evidence)
            mode = "llm"
        else:
            answer = "以下为检索到的原文摘录，供核对（未作充分性判断）：\n\n" + evidence
            mode = "extractive"
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("empty generated answer")
        refs = list(dict.fromkeys(re.findall(r"\[S(\d+)\]", answer)))
        if not refs or any(not 1 <= int(r) <= len(docs) for r in refs):
            raise ValueError("answer must cite valid retrieved evidence IDs")
        sources = [dict(citation=f"S{r}", **docs[int(r) - 1]) for r in refs]
        return dict(answer=answer, sources=sources, mode=mode)
