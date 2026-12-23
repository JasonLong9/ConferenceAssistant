"""MySQL storage for the processing queue, recordings and task pagination."""

import hashlib
import time
from urllib.parse import unquote, urlsplit
from .observability import record_db_query


MYSQL_TASK_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS processing_tasks (
        task_id VARCHAR(64) PRIMARY KEY, meeting_id VARCHAR(200) NOT NULL,
        status VARCHAR(16) NOT NULL, stage VARCHAR(64) NOT NULL, progress INT NOT NULL,
        input_path TEXT NOT NULL, input_kind VARCHAR(32) NOT NULL, source_id VARCHAR(64),
        result_path TEXT, error TEXT, checkpoint_json LONGTEXT,
        worker_id VARCHAR(128), worker_pid INT, lease_until DOUBLE,
        created_at DOUBLE NOT NULL, updated_at DOUBLE NOT NULL,
        idempotency_key VARCHAR(512) UNIQUE, attempts INT NOT NULL DEFAULT 0,
        max_attempts INT NOT NULL DEFAULT 2,
        INDEX tasks_meeting_page (meeting_id, created_at DESC, task_id DESC),
        INDEX tasks_meeting_status_page (meeting_id, status, created_at DESC, task_id DESC)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS processing_sources (
        source_id VARCHAR(64) PRIMARY KEY, meeting_id VARCHAR(200) NOT NULL,
        filename TEXT NOT NULL, media_type VARCHAR(16) NOT NULL, sha256 CHAR(64) NOT NULL,
        content_version VARCHAR(128) NOT NULL, processing_method VARCHAR(32) NOT NULL,
        created_at DOUBLE NOT NULL, UNIQUE (meeting_id, sha256, content_version)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS index_jobs (
        task_id VARCHAR(64) PRIMARY KEY, status VARCHAR(16) NOT NULL DEFAULT 'queued',
        worker_id VARCHAR(128), lease_until DOUBLE, error TEXT, updated_at DOUBLE NOT NULL
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS recording_sessions (
        session_id VARCHAR(64) PRIMARY KEY, meeting_id VARCHAR(200) NOT NULL,
        status VARCHAR(16) NOT NULL, next_sequence INT NOT NULL DEFAULT 0,
        final_task_id VARCHAR(64), created_at DOUBLE NOT NULL, updated_at DOUBLE NOT NULL
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS recording_parts (
        session_id VARCHAR(64) NOT NULL, sequence INT NOT NULL, path TEXT NOT NULL,
        byte_count BIGINT NOT NULL, sha256 CHAR(64) NOT NULL, acknowledged INT NOT NULL DEFAULT 1,
        created_at DOUBLE NOT NULL, PRIMARY KEY(session_id, sequence),
        FOREIGN KEY(session_id) REFERENCES recording_sessions(session_id)
    ) ENGINE=InnoDB""",
)


class _Row(dict):
    """Support both named and positional access used by the task store."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


class _Result:
    def __init__(self, cursor):
        self.rowcount = cursor.rowcount
        self.rows = iter(map(_Row, cursor.fetchall())) if cursor.description else iter(())

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)

    def __iter__(self):
        return self.rows


class MySQLTaskConnection:
    def __init__(self, dsn):
        import pymysql

        url = urlsplit(dsn)
        database = unquote(url.path.removeprefix("/"))
        if url.scheme != "mysql" or not url.hostname or not url.username or not database or url.query or url.fragment:
            raise ValueError("expected mysql://user:password@host:port/database")
        self.connection = pymysql.connect(
            host=url.hostname, port=url.port or 3306, user=unquote(url.username),
            password=unquote(url.password or ""), database=database,
            charset="utf8mb4", collation="utf8mb4_bin", autocommit=True,
            connect_timeout=5, read_timeout=30, write_timeout=30,
            cursorclass=pymysql.cursors.DictCursor, client_flag=pymysql.constants.CLIENT.FOUND_ROWS,
        )
        self.lock_name = "conference_tasks_" + hashlib.sha256(database.encode()).hexdigest()[:32]
        self.locked = False

    def __enter__(self):
        return self

    def __exit__(self, error_type, error, traceback):
        try:
            if self.locked:
                if error_type is None:
                    self.commit()
                else:
                    self.connection.rollback()
        finally:
            self.connection.close()  # Also releases any advisory lock after a failure.

    def begin_write(self):
        # Serialize the read-then-write operations that SQLite guards with BEGIN IMMEDIATE.
        if self.execute("SELECT GET_LOCK(?, 10)", (self.lock_name,)).fetchone()[0] != 1:
            raise TimeoutError("timed out acquiring MySQL task write lock")
        self.locked = True
        self.connection.begin()

    def commit(self):
        self.connection.commit()
        if self.locked:
            self.execute("SELECT RELEASE_LOCK(?)", (self.lock_name,))
            self.locked = False

    def execute(self, sql, params=()):
        started = time.perf_counter()
        try:
            with self.connection.cursor() as cursor:
                cursor.execute(sql.replace("?", "%s"), params)
                return _Result(cursor)
        finally:
            record_db_query("mysql", time.perf_counter() - started)

    def executemany(self, sql, rows):
        with self.connection.cursor() as cursor:
            cursor.executemany(sql.replace("?", "%s"), rows)
