import fcntl
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from localmedia.config import Settings
from localmedia.legacy import LegacyBridge
from localmedia.storage import Store
from localmedia.volume import MediaError


class LegacyTest(unittest.TestCase):
    def setUp(self):
        parent = Path(__file__).resolve().parents[1] / ".test-tmp"
        parent.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.root = Path(self.temp.name)
        self.legacy = self.root / "legacy"
        self.legacy.mkdir()
        self.media = self.root / "media"
        self.media.mkdir()
        self.mount = patch("localmedia.volume._mac_mountpoint", return_value=None)
        self.mount.start()
        self.store = Store(self.root / "runtime" / "library.sqlite3")
        self.bridge = LegacyBridge(Settings(media_root=self.media, runtime=self.root / "runtime",
                                            legacy_root=self.legacy), self.store)
        self.discovery = patch.object(self.bridge, "discover", return_value=None)
        self.discovery.start()
        (self.legacy / "dashboard.lock").touch()

    def tearDown(self):
        self.bridge.release()
        self.discovery.stop()
        self.store.close()
        self.mount.stop()
        self.temp.cleanup()

    def test_exclusive_handoff(self):
        with (self.legacy / "dashboard.lock").open("rb") as old:
            fcntl.flock(old, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(MediaError):
                self.bridge.acquire()
            fcntl.flock(old, fcntl.LOCK_UN)
        self.bridge.acquire()
        with (self.legacy / "dashboard.lock").open("rb") as other:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_import_reads_only_business_columns(self):
        path = self.legacy / "dashboard.sqlite3"
        with sqlite3.connect(path) as con:
            con.executescript("""
                CREATE TABLE settings(key TEXT,value TEXT);
                CREATE TABLE media(id INTEGER,kind TEXT,date TEXT,text TEXT,name TEXT,
                    size INTEGER,path TEXT,status TEXT,seen INTEGER);
                INSERT INTO settings VALUES('sync_marker','4');
                INSERT INTO settings VALUES('last_sync','2025-01-01T00:00:00+00:00');
                INSERT INTO media VALUES(1,'视频','2025-01-01T00:00:00Z','模拟','sample.mp4',8,NULL,'未下载',4);
                INSERT INTO media VALUES(2,'图片','2025-01-01T00:00:00Z','模拟','sample.jpg',8,NULL,'未下载',3);
            """)
        before = hashlib.sha256(path.read_bytes()).digest()
        self.bridge.acquire()
        result = self.bridge.import_database()
        self.assertEqual(result, {"imported": True, "count": 1})
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), before)
        self.assertEqual(len(self.store.all("SELECT * FROM messages")), 1)
        Path(str(path) + "-wal").write_bytes(b"unmerged")
        with self.assertRaises(MediaError):
            self.bridge.import_database()

    def test_poll_only_gets_state(self):
        payload = {"rows": [{"id": 1, "kind": "视频", "date": "2025-01-01T00:00:00Z",
                             "text": "模拟", "size": 8, "status": "未下载", "current": True}],
                   "state": {"task": None, "last_sync": "2025-01-01T00:00:00Z"},
                   "synced": True, "mounted": True}
        opener = Mock()
        opener.open.return_value = io.BytesIO(json.dumps(payload).encode())
        with patch.object(self.bridge, "discover", return_value="http://127.0.0.1:12345"), \
             patch("urllib.request.build_opener", return_value=opener):
            self.bridge.poll()
        opener.open.assert_called_once_with("http://127.0.0.1:12345/api/state", timeout=3)
        self.assertEqual(len(self.store.all("SELECT * FROM messages")), 1)

    def test_import_rows_updates_media_mp4_title_and_revision(self):
        with self.store.write() as con:
            con.execute("""INSERT INTO files(id,relative_path,kind,bytes,mtime_ns,version,title,caption,sent_at,scan_id)
                VALUES('f1','dashboard_downloads/1/media.mp4','video',8,1,'v1','media.mp4','','2025-01-01T00:00:00+00:00','s1')""")
            con.execute("""INSERT INTO files(id,relative_path,kind,bytes,mtime_ns,version,title,caption,sent_at,scan_id)
                VALUES('f2','dashboard_downloads/2/media.mp4','video',8,1,'v2','media.mp4','','2025-01-01T00:00:00+00:00','s1')""")
        payload = {"rows": [
            {"id": 1, "kind": "视频", "grouped_id": 77, "date": "2025-01-01T00:00:00Z",
             "text": "群组消息名称\n更多内容", "size": 8, "status": "已下载",
             "path": str(self.media / "dashboard_downloads/1/media.mp4"), "current": True},
            {"id": 2, "kind": "视频", "grouped_id": 77, "date": "2025-01-01T00:00:01Z",
             "text": "", "size": 8, "status": "已下载",
             "path": str(self.media / "dashboard_downloads/2/media.mp4"), "current": True},
        ], "state": {"task": None, "last_sync": "2025-01-01T00:00:00Z"}, "synced": True, "mounted": True}
        self.bridge.import_rows(payload["rows"], payload["state"])
        rows = {r["id"]: r for r in self.store.all("SELECT id,title,group_title FROM files")}
        self.assertEqual(rows["f1"]["title"], "群组消息名称")
        self.assertEqual(rows["f1"]["group_title"], "群组消息名称")
        self.assertEqual(rows["f2"]["title"], "群组消息名称")
        self.assertEqual(rows["f2"]["group_title"], "群组消息名称")
        self.assertIsNotNone(self.store.get("media_revision"))

    def test_session_is_read_only(self):
        from telethon.sessions import SQLiteSession
        session_path = self.legacy / "fixture.session"
        session = SQLiteSession(str(session_path))
        session.close()
        before = hashlib.sha256(session_path.read_bytes()).digest()
        (self.legacy / "dashboard.py").write_text(
            "from pathlib import Path\n"
            "def client_create():\n"
            "    from telethon import TelegramClient\n"
            "    return TelegramClient(str(Path(__file__).parent / 'fixture.session'))\n"
            "def config():\n"
            "    return {'channel_username': 'synthetic'}\n", encoding="utf8")
        self.bridge.acquire()
        with patch("telethon.TelegramClient", side_effect=lambda session: session):
            readonly, channel = self.bridge.client()
        self.assertEqual(channel, "synthetic")
        with self.assertRaises(sqlite3.OperationalError):
            readonly._cursor().execute("DELETE FROM sessions")
        readonly.close()
        self.assertEqual(hashlib.sha256(session_path.read_bytes()).digest(), before)


if __name__ == "__main__":
    unittest.main()
