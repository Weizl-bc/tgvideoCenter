import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .volume import MediaError, volume_id


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS files (
 id TEXT PRIMARY KEY, relative_path TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
 bytes INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, version TEXT NOT NULL,
 available INTEGER NOT NULL DEFAULT 1, duration_ms INTEGER, codec TEXT,
 width INTEGER, height INTEGER, title TEXT NOT NULL, caption TEXT NOT NULL DEFAULT '',
 group_title TEXT, sent_at TEXT, scan_id TEXT
);
CREATE INDEX IF NOT EXISTS files_kind ON files(kind,available,sent_at,mtime_ns);
CREATE TABLE IF NOT EXISTS playback (
 file_id TEXT PRIMARY KEY, version TEXT NOT NULL, position_ms INTEGER NOT NULL,
 completed INTEGER NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
 id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, title TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
 snapshot_id TEXT NOT NULL, id TEXT NOT NULL, channel_id TEXT NOT NULL,
 media_id TEXT, grouped_id TEXT, sent_at TEXT, caption TEXT NOT NULL DEFAULT '',
 kind TEXT NOT NULL, name TEXT, expected_bytes INTEGER,
 PRIMARY KEY(snapshot_id,id)
);
CREATE INDEX IF NOT EXISTS messages_page ON messages(snapshot_id,kind,sent_at,id);
CREATE TABLE IF NOT EXISTS links (
 channel_id TEXT NOT NULL, message_id TEXT NOT NULL, media_id TEXT NOT NULL DEFAULT '',
 file_id TEXT NOT NULL, source TEXT NOT NULL, confidence TEXT NOT NULL,
 reason TEXT NOT NULL, variant TEXT,
 PRIMARY KEY(channel_id,message_id,media_id,file_id)
);
CREATE TABLE IF NOT EXISTS legacy_marks (
 snapshot_id TEXT NOT NULL, message_id TEXT NOT NULL, status TEXT NOT NULL,
 PRIMARY KEY(snapshot_id,message_id)
);
CREATE TABLE IF NOT EXISTS legacy_refs (
 snapshot_id TEXT NOT NULL, message_id TEXT NOT NULL, relative_path TEXT NOT NULL,
 verified_hint INTEGER NOT NULL, PRIMARY KEY(snapshot_id,message_id,relative_path)
);
CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, type TEXT NOT NULL,
 status TEXT NOT NULL, snapshot_id TEXT, created_at TEXT NOT NULL, finished_at TEXT,
 error TEXT, current_id TEXT, received INTEGER NOT NULL DEFAULT 0,
 total_bytes INTEGER, speed REAL, retry_at TEXT, queue_ready INTEGER NOT NULL DEFAULT 0, approved TEXT
);
CREATE TABLE IF NOT EXISTS job_items (
 job_id TEXT NOT NULL, message_id TEXT NOT NULL, media_id TEXT, ordinal INTEGER NOT NULL,
 status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, received INTEGER NOT NULL DEFAULT 0,
 expected INTEGER, error TEXT, separate INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(job_id,message_id)
);
CREATE INDEX IF NOT EXISTS jobs_order ON job_items(job_id,ordinal);
"""


class Store:
    """内存 SQLite 支持断盘期间查询；每次事务完成后原子保存本项目的检查点。"""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.dirty = False
        self.storage_error = False
        self.runtime_dev = path.parent.stat().st_dev
        self.runtime_identity = volume_id(path.parent)
        if path.is_file():
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as source:
                source.backup(self.conn)
        if self.conn.execute("PRAGMA user_version").fetchone()[0] > 1:
            raise RuntimeError("索引版本高于当前程序")
        self.conn.executescript(SCHEMA)
        for table, column, definition in (
            ("files", "group_title", "TEXT"),
            ("job_items", "separate", "INTEGER NOT NULL DEFAULT 0"),
            ("jobs", "queue_ready", "INTEGER NOT NULL DEFAULT 0"),
            ("jobs", "approved", "TEXT"),
        ):
            columns = {row[1] for row in self.conn.execute("PRAGMA table_info(" + table + ")")}
            if column not in columns:
                self.conn.execute("ALTER TABLE " + table + " ADD COLUMN " + column + " " + definition)
        self.conn.execute("PRAGMA user_version=1")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.checkpoint()

    def checkpoint(self):
        with self.lock:
            try:
                if (self.path.parent.stat().st_dev != self.runtime_dev
                        or volume_id(self.path.parent) != self.runtime_identity):
                    raise OSError("runtime volume changed")
                temporary = self.path.with_suffix(".checkpoint")
                fd = os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                os.close(fd)
                with sqlite3.connect(temporary) as target:
                    self.conn.backup(target)
                with temporary.open("rb") as handle:
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
                self.dirty = False
                self.storage_error = False
            except (OSError, sqlite3.Error, MediaError):
                self.dirty = True
                self.storage_error = True

    @contextmanager
    def write(self):
        with self.lock:
            with self.conn:
                yield self.conn
            self.dirty = True
            self.checkpoint()

    def all(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(row) for row in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args=()) -> dict | None:
        rows = self.all(sql, args)
        return rows[0] if rows else None

    def get(self, key: str, default=None):
        row = self.one("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else default

    @staticmethod
    def put(conn, key: str, value: str):
        conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    def close(self):
        with self.lock:
            if self.dirty:
                self.checkpoint()
            self.conn.close()
