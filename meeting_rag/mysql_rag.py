"""MySQL metadata for the meeting knowledge base."""

from threading import local

from .mysql_tasks import MySQLTaskConnection


MYSQL_RAG_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS settings (
        `key` VARCHAR(64) PRIMARY KEY, value TEXT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS meetings (
        meeting_id VARCHAR(200) PRIMARY KEY, meeting_name TEXT NOT NULL,
        ready_version CHAR(64), pending_version CHAR(64), status VARCHAR(16) NOT NULL,
        error TEXT, updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
        visible BOOLEAN AS (ready_version IS NOT NULL) STORED,
        INDEX meetings_visible_page (visible, updated_at DESC, meeting_id DESC)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS chunks (
        chunk_id CHAR(64) PRIMARY KEY, meeting_id VARCHAR(200) NOT NULL,
        meeting_name TEXT NOT NULL, content LONGTEXT NOT NULL,
        source_type VARCHAR(16) NOT NULL, chunk_index INT NOT NULL,
        source_version CHAR(64) NOT NULL, speaker_id TEXT, start_time DOUBLE, end_time DOUBLE,
        snapshot CHAR(64) NOT NULL, created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
        INDEX chunk_snapshot (snapshot), INDEX chunks_meeting_snapshot (meeting_id, snapshot)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
)


class MySQLRagDatabase:
    """Connection per read or transaction, with no shared driver connection across threads."""

    def __init__(self, dsn):
        self.dsn = dsn
        self.active = local()
        with MySQLTaskConnection(dsn) as db:
            for sql in MYSQL_RAG_SCHEMA:
                db.execute(sql)

    def __enter__(self):
        if hasattr(self.active, "db"):
            raise RuntimeError("nested metadata transaction")
        db = MySQLTaskConnection(self.dsn)
        try:
            db.connection.begin()
        except Exception:
            db.connection.close()
            raise
        self.active.db = db
        return self

    def __exit__(self, error_type, error, traceback):
        db = self.active.db
        try:
            if error_type is None:
                db.commit()
            else:
                db.connection.rollback()
        finally:
            del self.active.db
            db.connection.close()

    def execute(self, sql, params=()):
        if hasattr(self.active, "db"):
            return self.active.db.execute(sql, params)
        with MySQLTaskConnection(self.dsn) as db:
            return db.execute(sql, params)

    def executemany(self, sql, rows):
        self.active.db.executemany(sql, rows)

    def close(self):
        # Each operation owns its connection.
        pass
