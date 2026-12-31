import asyncio
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from localmedia.app import create_app, parse_range
from localmedia.config import Settings
from localmedia.storage import Store
from localmedia.volume import MediaError, Volume


TEST_ROOT = Path(__file__).resolve().parents[1] / ".test-tmp"


class FakeBridge:
    def __init__(self, settings, store):
        self.owned = True

    def poll(self):
        pass

    def state(self):
        return {"owned": self.owned, "running": False, "url": None, "lastSeen": None, "task": None}

    def acquire(self):
        self.owned = True

    def import_database(self):
        return {"imported": False}

    def release(self):
        self.owned = False


class FakeTelegram:
    records = []
    payloads = {}
    transfers = []
    fail_after = None
    slow = False

    def __init__(self, bridge):
        self.channel_id = "123"
        self.title = "模拟频道"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def messages(self):
        for index, record in enumerate(self.records):
            if self.fail_after is not None and index >= self.fail_after:
                raise OSError("simulated network failure")
            yield record
            await asyncio.sleep(0)

    async def fetch(self, mid):
        item = next((r for r in self.records if r["id"] == mid), None)
        return item, item

    async def transfer(self, message, handle, progress):
        self.transfers.append(message["id"])
        data = self.payloads[message["id"]]
        for offset in range(0, len(data), 1024):
            chunk = data[offset:offset + 1024]
            handle.write(chunk)
            progress(offset + len(chunk), len(data))
            await asyncio.sleep(0.02 if self.slow else 0)


class StationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        TEST_ROOT.mkdir(exist_ok=True)
        cls.assets = tempfile.TemporaryDirectory(dir=TEST_ROOT)
        video = Path(cls.assets.name) / "sample.mp4"
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            raise unittest.SkipTest("需要 FFmpeg 和 FFprobe")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=12",
                        "-t", "1", "-c:v", "mpeg4", "-y", str(video)], check=True, capture_output=True)
        cls.video = video.read_bytes()
        photo = io.BytesIO()
        Image.new("RGB", (64, 48), "orange").save(photo, "JPEG")
        cls.photo = photo.getvalue()

    @classmethod
    def tearDownClass(cls):
        cls.assets.cleanup()

    def setUp(self):
        self.mount_mock = patch("localmedia.volume._mac_mountpoint", return_value=None)
        self.mount_mock.start()
        self.temp = tempfile.TemporaryDirectory(dir=TEST_ROOT)
        self.root = Path(self.temp.name)
        self.media = self.root / "media"
        self.media.mkdir()
        self.settings = Settings(media_root=self.media, runtime=self.root / "runtime",
                                 legacy_root=self.root / "legacy", legacy_enabled=False, auto_scan=False)
        FakeTelegram.records = [
            self.record("12", "video", self.video), self.record("11", "photo", self.photo),
            self.record("10", "video", self.video),
        ]
        FakeTelegram.payloads = {"12": self.video, "11": self.photo, "10": self.video}
        FakeTelegram.transfers = []
        FakeTelegram.fail_after = None
        FakeTelegram.slow = False
        self.app = create_app(self.settings, FakeBridge, FakeTelegram)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))
        self.client.__enter__()
        token = self.client.get("/api/v1/session").json()["token"]
        self.headers = {"Origin": "http://127.0.0.1:8765", "X-Local-Token": token}
        self.app.state.services[4].delays = (0, 0)
        self.n = 0

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()
        self.mount_mock.stop()

    @staticmethod
    def record(mid, kind, payload):
        return {"id": mid, "media_id": "5" + mid, "grouped_id": "8", "sent_at": "2025-01-01T00:00:00+00:00",
                "caption": "模拟媒体 " + mid, "kind": kind, "name": mid + (".mp4" if kind == "video" else ".jpg"),
                "expected_bytes": len(payload)}

    def post(self, path, body=None):
        return self.client.post("/api/v1" + path, headers=self.headers, json=body or {})

    def start(self, path, **body):
        self.n += 1
        response = self.post(path, {"requestId": "test-request-" + str(self.n), **body})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["id"]

    def wait_job(self, jid, statuses=("finished", "failed", "paused"), timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.client.get("/api/v1/jobs/" + jid).json()
            if job["status"] in statuses:
                return job
            time.sleep(.02)
        self.fail("任务未在时限内完成")

    def sync(self):
        job = self.wait_job(self.start("/jobs/sync"))
        self.assertEqual(job["status"], "finished", job)
        return self.client.get("/api/v1/state").json()["channel"]["snapshotId"]

    def scan(self):
        job = self.wait_job(self.start("/jobs/scan"))
        self.assertEqual(job["status"], "finished", job)

    def test_security_and_validation(self):
        self.assertEqual(self.client.get("/api/v1/state", headers={"Host": "evil.test"}).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/state", headers={"Origin": "https://evil.test"}).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/jobs/scan", json={"requestId": "abcdefgh"}).status_code, 403)
        self.assertEqual(self.post("/jobs/scan", {"requestId": "!"}).status_code, 400)
        self.assertEqual(self.client.get("/api/v1/library?pageSize=7").status_code, 400)
        self.assertEqual(self.client.get("/api/v1/media/../../x/content").status_code, 404)

    def test_index_metadata_search_pagination_and_symlinks(self):
        folder = self.media / "history"
        folder.mkdir()
        (folder / "clip.mp4").write_bytes(self.video)
        (folder / "ignored.mp4.part").write_bytes(b"partial")
        (folder / ".hidden.mp4").write_bytes(b"hidden")
        (folder / "empty.jpg").touch()
        outside = self.root / "outside.mp4"
        outside.write_bytes(b"outside")
        (folder / "link.mp4").symlink_to(outside)
        (folder / "data.json").write_text(json.dumps({
            "id": 12, "peer_id": {"channel_id": 123}, "date": "2025-01-01T00:00:00Z", "message": "模拟说明",
            "media": {"_": "MessageMediaDocument", "document": {"id": 512, "mime_type": "video/mp4",
                      "size": len(self.video), "attributes": [{"_": "DocumentAttributeFilename", "file_name": "clip.mp4"}]}}
        }), encoding="utf8")
        (folder / "media.json").write_text(json.dumps([{"fileName": "clip.mp4", "size": len(self.video)}]))
        self.scan()
        page = self.client.get("/api/v1/library", params={"q": "模拟说明"}).json()
        self.assertEqual(page["total"], 1)
        self.assertEqual(self.client.get("/api/v1/library").json()["total"], 1)
        volume = self.app.state.services[1]
        for path in ("../outside.mp4", "history/link.mp4", "/outside.mp4", "history/.hidden.mp4"):
            with self.assertRaises(MediaError):
                volume.open_file(path)
        self.assertEqual(self.client.get("/api/v1/library", params={"q": "12"}).json()["total"], 1)

    def test_range_progress_and_cover(self):
        (self.media / "sample.mp4").write_bytes(self.video)
        self.scan()
        item = self.client.get("/api/v1/library").json()["items"][0]
        url = "/api/v1/media/" + item["id"] + "/content"
        response = self.client.get(url, headers={"Range": "bytes=2-11"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, self.video[2:12])
        self.assertEqual(self.client.get(url, headers={"Range": "bytes=-9"}).content, self.video[-9:])
        self.assertEqual(self.client.get(url, headers={"Range": "bytes=999999999-"}).status_code, 416)
        self.assertEqual(self.client.head(url).headers["content-length"], str(len(self.video)))
        self.assertEqual(self.client.get(url, headers={"Range": "bytes=0-1", "If-Range": '"old"'}).status_code, 200)
        result = self.post("/media/" + item["id"] + "/progress", {"version": item["version"], "positionMs": 350})
        self.assertEqual(result.status_code, 200)
        continued = self.client.get("/api/v1/library?continueWatching=true").json()
        self.assertEqual(continued["items"][0]["positionMs"], 350)
        self.assertEqual(self.post("/media/" + item["id"] + "/progress",
                                   {"version": "old", "positionMs": 1}).status_code, 409)
        cover = item["cover"].split("?")[0]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            response = self.client.get(cover)
            if response.status_code != 202:
                break
            time.sleep(.05)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/jpeg")

    def test_sync_failure_preserves_snapshot(self):
        snapshot = self.sync()
        FakeTelegram.fail_after = 1
        job = self.wait_job(self.start("/jobs/sync"))
        self.assertEqual(job["status"], "paused")
        state = self.client.get("/api/v1/state").json()
        self.assertEqual(state["channel"]["snapshotId"], snapshot)
        self.assertEqual(self.client.get("/api/v1/channel/messages").json()["total"], 3)

    def test_batch_order_skip_photo_and_repeat(self):
        snapshot = self.sync()
        job = self.wait_job(self.start("/jobs/download", scope="allVideos", snapshotId=snapshot))
        self.assertEqual(job["status"], "finished", job)
        self.assertEqual(FakeTelegram.transfers, ["12", "10"])
        self.assertEqual(job["completed"], 2)
        self.assertEqual(self.client.get("/api/v1/library").json()["total"], 2)
        snapshot = self.client.get("/api/v1/state").json()["channel"]["snapshotId"]
        repeated = self.wait_job(self.start("/jobs/download", scope="allVideos", snapshotId=snapshot))
        self.assertEqual(repeated["total"], 0)
        self.assertEqual(FakeTelegram.transfers, ["12", "10"])

    def test_selected_photo_video_and_idempotency(self):
        snapshot = self.sync()
        body = {"requestId": "same-request", "scope": "selected", "snapshotId": snapshot, "messageIds": ["11", "12", "11"]}
        response = self.post("/jobs/download", body)
        self.assertEqual(response.status_code, 202)
        jid = response.json()["id"]
        self.assertEqual(self.wait_job(jid)["completed"], 2)
        self.assertEqual(self.post("/jobs/download", body).json()["id"], jid)
        self.assertEqual(self.client.get("/api/v1/library?kind=photo").json()["total"], 1)
        self.assertEqual(self.client.get("/api/v1/library").json()["total"], 1)
        self.assertEqual(self.post("/jobs/download", {**body, "requestId": "other-request"}).status_code, 409)

    def test_pause_resume_and_conflict(self):
        snapshot = self.sync()
        FakeTelegram.slow = True
        jid = self.start("/jobs/download", scope="selected", snapshotId=snapshot, messageIds=["12", "11"])
        self.wait_job(jid, ("running",))
        self.assertEqual(self.post("/jobs/sync", {"requestId": "conflict-request"}).status_code, 409)
        self.assertEqual(self.post("/jobs/" + jid + "/pause", {"requestId": "pause-request"}).status_code, 200)
        self.assertEqual(self.wait_job(jid)["status"], "paused")
        FakeTelegram.slow = False
        self.assertEqual(self.post("/jobs/" + jid + "/resume", {"requestId": "resume-request"}).status_code, 200)
        self.assertEqual(self.wait_job(jid)["completed"], 2)

    def test_offline_and_volume_identity(self):
        self.scan()
        store, volume, *_ = self.app.state.services
        alternate = Volume(self.media, store, identity=lambda root: "different-volume")
        self.assertFalse(alternate.check(force=True)["online"])
        self.media.rename(self.root / "detached")
        self.assertFalse(volume.check(force=True)["online"])
        self.assertEqual(self.post("/jobs/scan", {"requestId": "offline-scan"}).status_code, 503)
        (self.root / "detached").rename(self.media)
        self.assertTrue(volume.check(force=True)["online"])

    def test_takeover_required(self):
        self.app.state.services[3].owned = False
        self.assertEqual(self.post("/jobs/sync", {"requestId": "no-takeover"}).status_code, 409)
        self.assertEqual(self.post("/control/takeover").status_code, 200)
        self.sync()

    def test_checkpoint_and_version_change(self):
        file = self.media / "sample.mp4"
        file.write_bytes(self.video)
        self.scan()
        item = self.client.get("/api/v1/library").json()["items"][0]
        self.post("/media/" + item["id"] + "/progress", {"version": item["version"], "positionMs": 50})
        file.write_bytes(self.video + b"changed")
        self.scan()
        updated = self.client.get("/api/v1/library").json()["items"][0]
        self.assertNotEqual(item["version"], updated["version"])
        self.assertEqual(updated["positionMs"], 0)
        snapshot = self.root / "runtime" / "library.sqlite3"
        self.assertTrue(snapshot.is_file())
        self.assertGreater(snapshot.stat().st_size, 0)

    def test_range_parser(self):
        self.assertEqual(parse_range("bytes=0-1023", 4096), (0, 1023))
        self.assertEqual(parse_range("bytes=1024-", 4096), (1024, 4095))
        self.assertEqual(parse_range("bytes=-1024", 4096), (3072, 4095))
        self.assertIsNone(parse_range("bytes=0-1,4-5", 4096))
        with self.assertRaises(ValueError):
            parse_range("bytes=4096-", 4096)

    def test_default_media_root_points_to_tg_data(self):
        from localmedia.config import PROJECT
        self.assertEqual(Settings().media_root, PROJECT.parent / "tg_data")

    def test_crash_recovery_registers_published_file_without_retransfer(self):
        snapshot = self.sync()
        dest12 = self.media / "dashboard_downloads" / "12"
        dest12.mkdir(parents=True)
        (dest12 / "media.mp4").write_bytes(self.video)
        dest10 = self.media / "dashboard_downloads" / "10"
        dest10.mkdir(parents=True)
        (dest10 / "media.mp4").write_bytes(self.video[:16])
        job = self.wait_job(self.start("/jobs/download", scope="selected", snapshotId=snapshot, messageIds=["12", "10"]))
        self.assertEqual(job["status"], "finished", job)
        self.assertEqual(FakeTelegram.transfers, [])
        items = {item["id"]: item["status"] for item in job["items"]}
        self.assertEqual(items, {"12": "skipped", "10": "review"})
        self.assertEqual(self.client.get("/api/v1/library").json()["total"], 1)

    def test_cover_cache_lru_eviction_and_cleanup(self):
        for name in ("first.jpg", "second.jpg"):
            out = io.BytesIO()
            Image.new("RGB", (600, 400), "teal" if name == "first.jpg" else "coral").save(out, "JPEG", quality=95)
            (self.media / name).write_bytes(out.getvalue())
        self.scan()
        items = self.client.get("/api/v1/library?kind=photo").json()["items"]
        self.assertEqual(len(items), 2)
        previews = self.app.state.services[5]

        def fetch_cover(item):
            url = item["cover"].split("?")[0]
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                resp = self.client.get(url)
                if resp.status_code != 202:
                    return resp
                time.sleep(.05)
            self.fail("封面生成超时")

        first_resp = fetch_cover(items[0])
        self.assertEqual(first_resp.status_code, 200)
        first_cover = next(p for p in previews.directory.iterdir() if items[0]["id"] in p.name)
        old_time = time.time() - 60
        os.utime(first_cover, (old_time, old_time))
        previews.limit = len(first_resp.content) + 100
        second_resp = fetch_cover(items[1])
        self.assertEqual(second_resp.status_code, 200)
        cached = [p for p in previews.directory.iterdir() if p.suffix == ".jpg"]
        self.assertEqual(len(cached), 1)
        self.assertIn(items[1]["id"], cached[0].name)
        self.assertEqual(list(previews.directory.glob("*.tmp")), [])

    def test_content_if_none_match_and_metadata_fields(self):
        (self.media / "p1.jpg").write_bytes(self.photo)
        (self.media / "p2.jpg").write_bytes(self.photo)
        self.scan()
        page = self.client.get("/api/v1/library?kind=photo").json()
        self.assertEqual(page["fileCount"], 2)
        first, second = page["items"]
        detail = self.client.get("/api/v1/media/" + first["id"]).json()
        self.assertEqual(detail["nextId"], second["id"])
        self.assertEqual(detail["nextVersion"], second["version"])
        url = f"/api/v1/media/{first['id']}/content"
        etag = '"' + first["version"] + '"'
        self.assertEqual(self.client.get(url, headers={"If-None-Match": etag}).status_code, 304)
        self.assertEqual(self.client.get(url, headers={"If-None-Match": '"stale"'}).status_code, 200)

    def test_channel_preview_review_bytes_and_space_gap(self):
        snapshot = self.sync()
        dest = self.media / "dashboard_downloads" / "12"
        dest.mkdir(parents=True)
        (dest / "media.mp4").write_bytes(b"bad")
        self.scan()
        preview = self.client.get("/api/v1/channel/preview").json()
        self.assertEqual(preview["snapshotId"], snapshot)
        self.assertEqual(preview["review"], 1)
        self.assertEqual(preview["reviewKnownBytes"], len(self.video))
        self.assertEqual(preview["reviewUnknown"], 0)
        from localmedia.telegram import open_destination
        fake_usage = shutil._ntuple_diskusage(100, 99, 1)
        with patch("localmedia.telegram.shutil.disk_usage", return_value=fake_usage):
            with self.assertRaises(MediaError) as ctx:
                open_destination(self.app.state.services[1], FakeTelegram.records[2])
        self.assertIn("缺少约", ctx.exception.message)

    def test_maintenance_previews_are_read_only(self):
        import contextlib
        import sqlite3
        from localmedia import maintenance
        (self.media / "clip.mp4").write_bytes(self.video)
        (self.media / "pic.jpg").write_bytes(self.photo)
        (self.media / "wip.mp4.part").write_bytes(b"part")
        (self.media / "empty.mp4").touch()
        (self.media / "data.json").write_text("{}")
        legacy_dir = self.root / "legacy"
        legacy_dir.mkdir()
        (legacy_dir / "dashboard.lock").touch()
        db = legacy_dir / "dashboard.sqlite3"
        with contextlib.closing(sqlite3.connect(db)) as con:
            con.executescript("""
                CREATE TABLE settings(key TEXT,value TEXT);
                CREATE TABLE media(id INTEGER,kind TEXT,status TEXT,seen INTEGER);
                INSERT INTO settings VALUES('sync_marker','7');
                INSERT INTO settings VALUES('last_sync','2025-01-01T00:00:00Z');
                INSERT INTO media VALUES(1,'视频','已下载',7);
                INSERT INTO media VALUES(2,'图片','未下载',7);
            """)
        before = hashlib.sha256(db.read_bytes()).digest()
        settings = Settings(media_root=self.media, runtime=self.root / "runtime",
                            legacy_root=legacy_dir, legacy_enabled=False, auto_scan=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            maintenance.scan_preview(settings)
            maintenance.legacy_preview(settings)
        text = out.getvalue()
        self.assertIn("有效视频: 1 个", text)
        self.assertIn("有效图片: 1 张", text)
        self.assertIn(".part 1", text)
        self.assertIn("零字节 1", text)
        self.assertIn("当前快照: 2 / 总记录 2", text)
        self.assertEqual(hashlib.sha256(db.read_bytes()).digest(), before)

    def test_sync_job_reports_scanned_count_and_floodwait_loop(self):
        snapshot = self.sync()
        job = self.client.get("/api/v1/state").json()["latestJob"]
        self.assertIn("scanned", job)

        class FloodWaitError(Exception):
            def __init__(self, seconds):
                self.seconds = seconds

        class FloodOnceTelegram(FakeTelegram):
            hit = False

            async def transfer(self, message, handle, progress):
                if not FloodOnceTelegram.hit and message["id"] == "12":
                    FloodOnceTelegram.hit = True
                    raise FloodWaitError(0)
                await super().transfer(message, handle, progress)

        self.app.state.services[4].telegram_factory = FloodOnceTelegram
        jid = self.start("/jobs/download", scope="selected", snapshotId=snapshot, messageIds=["12", "11"])
        finished = self.wait_job(jid)
        self.assertEqual(finished["status"], "finished", finished)
        self.assertEqual(finished["completed"], 2)
        self.assertEqual(finished["failed"], 0)

    def test_group_title_from_cross_folder_history(self):
        def write_entry(folder_name, mid, kind, filename, payload, media_id, text, grouped_id=777, date="2025-01-01T00:00:00Z"):
            folder = self.media / folder_name
            folder.mkdir()
            (folder / filename).write_bytes(payload)
            if kind == "photo":
                media = {"_": "MessageMediaPhoto", "photo": {"id": media_id}}
                entries = [{"fileName": filename, "message_id": mid, "media_id": str(media_id)}]
            else:
                media = {"_": "MessageMediaDocument", "document": {
                    "id": media_id, "mime_type": "video/mp4", "size": len(payload),
                    "attributes": [{"_": "DocumentAttributeFilename", "file_name": filename}],
                }}
                entries = [{"fileName": filename, "size": len(payload)}]
            (folder / "data.json").write_text(json.dumps({
                "id": mid, "peer_id": {"channel_id": 123}, "grouped_id": grouped_id,
                "date": date, "message": text, "media": media,
            }), encoding="utf8")
            (folder / "media.json").write_text(json.dumps(entries), encoding="utf8")

        write_entry("101", 101, "photo", "p1.jpg", self.photo, 901, "\n海边合集\n第二行")
        write_entry("102", 102, "video", "v2.mp4", self.video, 902, "")
        write_entry("103", 103, "video", "v3.mp4", self.video, 903, "单独视频标题")
        write_entry("104", 104, "photo", "p4.jpg", self.photo, 904, "")
        self.scan()
        videos = {item["id"]: item for item in self.client.get("/api/v1/library?kind=video").json()["items"]}
        photos = {item["id"]: item for item in self.client.get("/api/v1/library?kind=photo").json()["items"]}
        v2 = next(self.client.get("/api/v1/media/" + fid).json() for fid in videos if videos[fid]["title"] == "海边合集")
        v3 = next(self.client.get("/api/v1/media/" + fid).json() for fid in videos if videos[fid]["title"] == "单独视频标题")
        p1 = next(self.client.get("/api/v1/media/" + fid).json() for fid in photos if photos[fid]["title"] == "海边合集")
        p4 = next(self.client.get("/api/v1/media/" + fid).json() for fid in photos if photos[fid]["title"] == "p4.jpg")
        self.assertEqual(v2["groupTitle"], "海边合集")
        self.assertEqual(v3["groupTitle"], "海边合集")
        self.assertEqual(p1["groupTitle"], "海边合集")
        self.assertEqual(p4["groupTitle"], "海边合集")

    def test_group_title_from_snapshot_download_and_migration(self):
        FakeTelegram.records = [
            {**self.record("12", "video", self.video), "caption": ""},
            {**self.record("11", "photo", self.photo), "caption": "相册总标题\n详情", "sent_at": "2025-01-01T00:00:00+00:00"},
            {**self.record("10", "video", self.video), "caption": "单条说明", "sent_at": "2025-01-01T00:00:05+00:00"},
        ]
        FakeTelegram.payloads["10"] = self.video
        snapshot = self.sync()
        job = self.wait_job(self.start("/jobs/download", scope="selected", snapshotId=snapshot, messageIds=["12", "11", "10"]))
        self.assertEqual(job["status"], "finished", job)
        videos = self.client.get("/api/v1/library?kind=video").json()["items"]
        photos = self.client.get("/api/v1/library?kind=photo").json()["items"]
        self.assertEqual({v["title"] for v in videos}, {"相册总标题", "单条说明"})
        for item in videos + photos:
            detail = self.client.get("/api/v1/media/" + item["id"]).json()
            self.assertEqual(detail["groupTitle"], "相册总标题")
        # 模拟旧库缺少 group_title 列时的平滑升级。
        import contextlib
        import sqlite3
        legacy_db = self.root / "old-library.sqlite3"
        with contextlib.closing(sqlite3.connect(legacy_db)) as con:
            con.execute("""CREATE TABLE files (
                id TEXT PRIMARY KEY, relative_path TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
                bytes INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, version TEXT NOT NULL,
                available INTEGER NOT NULL DEFAULT 1, duration_ms INTEGER, codec TEXT,
                width INTEGER, height INTEGER, title TEXT NOT NULL, caption TEXT NOT NULL DEFAULT '',
                sent_at TEXT, scan_id TEXT
            )""")
            con.execute("PRAGMA user_version=1")
        migrated = Store(legacy_db)
        try:
            cols = {row[1] for row in migrated.conn.execute("PRAGMA table_info(files)")}
            self.assertIn("group_title", cols)
        finally:
            migrated.close()

    def test_dashboard_media_mp4_gets_message_and_group_title_on_reconcile(self):
        FakeTelegram.records = [
            {**self.record("12", "video", self.video), "caption": "", "grouped_id": "88", "name": "12.mp4"},
            {**self.record("11", "photo", self.photo), "caption": "群组说明文字\n第二行", "grouped_id": "88", "sent_at": "2025-01-01T00:00:00+00:00"},
            {**self.record("10", "video", self.video), "caption": "另一条视频说明", "grouped_id": None, "sent_at": "2025-01-01T00:00:05+00:00"},
        ]
        self.sync()
        for mid in ("12", "10"):
            folder = self.media / "dashboard_downloads" / mid
            folder.mkdir(parents=True)
            # 12 大小与 expected_bytes 一致（verified），10 大小不同（candidate）但目录 ID 匹配。
            (folder / "media.mp4").write_bytes(self.video if mid == "12" else self.video[:128])
        self.scan()
        videos = self.client.get("/api/v1/library?kind=video").json()["items"]
        self.assertEqual({v["title"] for v in videos}, {"群组说明文字", "另一条视频说明"})
        for item in videos:
            detail = self.client.get("/api/v1/media/" + item["id"]).json()
            if item["title"] == "群组说明文字":
                self.assertEqual(detail["groupTitle"], "群组说明文字")
        # candidate 不得被错误提升为 verified。
        store = self.app.state.services[0]
        link10 = store.one("SELECT confidence FROM links WHERE message_id='10'")
        self.assertEqual(link10["confidence"], "candidate")

    def test_history_folder_fallback_and_chat_id_text_fields(self):
        folder = self.media / "album_folder"
        folder.mkdir()
        (folder / "media.mp4").write_bytes(self.video)
        # 含一条纯文字同组消息和一条无说明视频（且文件名不匹配原始文件名），应展示群组文字但保持 links 为空。
        (folder / "data.json").write_text(json.dumps([
            {"id": 201, "peer_id": {"chat_id": 456}, "grouped_id": 999, "date": "2025-02-01T00:00:00Z", "text": "群组文字标题\n详情"},
            {"id": 202, "peer_id": {"chat_id": 456}, "grouped_id": 999, "date": "2025-02-01T00:00:01Z", "message": "",
             "media": {"_": "MessageMediaDocument", "document": {"id": 802, "mime_type": "video/mp4",
                       "size": len(self.video), "attributes": [{"_": "DocumentAttributeFilename", "file_name": "other.mp4"}]}}},
        ]), encoding="utf8")
        self.scan()
        page = self.client.get("/api/v1/library?kind=video").json()
        self.assertEqual(page["items"][0]["title"], "群组文字标题")
        detail = self.client.get("/api/v1/media/" + page["items"][0]["id"]).json()
        self.assertEqual(detail["groupTitle"], "群组文字标题")
        self.assertEqual(self.app.state.services[0].all("SELECT * FROM links"), [])

    def test_lan_read_and_progress_only(self):
        (self.media / "sample.mp4").write_bytes(self.video)
        self.scan()
        item = self.client.get("/api/v1/library").json()["items"][0]
        bridge = self.app.state.services[3]
        with patch.object(bridge, "state", return_value={"owned": True, "running": True, "url": "http://127.0.0.1:54337", "lastSeen": None, "task": None}):
            local_token = self.client.get("/api/v1/session").json()["token"]
            lan_client = TestClient(self.app, base_url="http://192.168.3.39:8765", client=("192.168.3.42", 50000))
            lan_state = lan_client.get("/api/v1/state")
            self.assertEqual(lan_state.status_code, 200)
            self.assertIsNone(lan_state.json()["legacy"]["url"])
            self.assertEqual(self.client.get("/api/v1/state").json()["legacy"]["url"], "http://127.0.0.1:54337")

        lan_token = lan_client.get("/api/v1/session").json()["token"]
        self.assertNotEqual(lan_token, local_token)
        # 本机令牌不能被局域网混用，局域网令牌也不能用于本机写操作。
        self.assertEqual(self.client.post(
            "/api/v1/jobs/scan",
            headers={"Origin": "http://127.0.0.1:8765", "X-Local-Token": lan_token},
            json={"requestId": "lan-token-on-local"},
        ).status_code, 403)
        self.assertEqual(lan_client.get("/api/v1/library").status_code, 200)
        self.assertEqual(lan_client.get("/api/v1/media/" + item["id"]).status_code, 200)
        self.assertEqual(lan_client.get(f"/api/v1/media/{item['id']}/content", headers={"Range": "bytes=0-15"}).status_code, 206)
        self.assertEqual(lan_client.get("/api/v1/channel/messages").status_code, 200)

        lan_headers = {"Origin": "http://192.168.3.39:8765", "X-Local-Token": lan_token}
        self.assertEqual(lan_client.post(
            f"/api/v1/media/{item['id']}/progress",
            headers=lan_headers,
            json={"version": item["version"], "positionMs": 500, "completed": False},
        ).status_code, 200)
        self.assertEqual(lan_client.post(
            f"/api/v1/media/{item['id']}/progress",
            headers={"Origin": "http://192.168.3.39:8765", "X-Local-Token": local_token},
            json={"version": item["version"], "positionMs": 600, "completed": False},
        ).status_code, 403)
        self.assertEqual(lan_client.post(
            f"/api/v1/media/{item['id']}/progress",
            headers={"Origin": "http://evil.invalid", "X-Local-Token": lan_token},
            json={"version": item["version"], "positionMs": 600, "completed": False},
        ).status_code, 403)

        spoofed = {"Origin": "http://192.168.3.39:8765", "X-Local-Token": local_token}
        for path in (
            "/api/v1/jobs/scan", "/api/v1/jobs/sync", "/api/v1/jobs/download",
            "/api/v1/control/takeover", "/api/v1/control/release", "/api/v1/control/import-legacy",
            "/api/v1/channel/match", f"/api/v1/media/{item['id']}/open", f"/api/v1/media/{item['id']}/reveal",
        ):
            self.assertEqual(lan_client.post(path, headers=spoofed, json={"requestId": "lan-blocked-1"}).status_code, 403, path)
        self.assertEqual(lan_client.get("/api/v1/channel/preview").status_code, 403)
        self.assertEqual(lan_client.get("/api/v1/state", headers={"Host": "127.0.0.1:8765"}).status_code, 403)
        self.assertEqual(lan_client.get("/api/v1/state", headers={"Host": "evil.test:8765"}).status_code, 403)

        mapped = TestClient(self.app, base_url="http://192.168.3.39:8765", client=("::ffff:192.168.3.43", 50000))
        self.assertEqual(mapped.get("/api/v1/state").status_code, 200)
        public = TestClient(self.app, base_url="http://192.168.3.39:8765", client=("8.8.8.8", 50000))
        self.assertEqual(public.get("/api/v1/state").status_code, 403)


if __name__ == "__main__":
    unittest.main()
