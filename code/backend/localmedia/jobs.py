import asyncio
import json
import os
import shutil
import time
import uuid
from collections import Counter, deque
from datetime import datetime, timedelta, timezone

from .storage import now
from .telegram import Telegram, extension, open_destination, publish, verify_file
from .volume import MediaError


def uid():
    return uuid.uuid4().hex


class Jobs:
    def __init__(self, store, library, volume, bridge, telegram_factory=Telegram, delays=(10, 30)):
        self.store = store
        self.library = library
        self.volume = volume
        self.bridge = bridge
        self.telegram_factory = telegram_factory
        self.delays = delays
        self.task = None
        self.task_id = None
        self.scan_task = None
        with store.write() as con:
            con.execute("""UPDATE jobs SET status='paused',error='服务中断，请恢复任务',speed=NULL
                WHERE status IN ('queued','running','waiting')""")
            con.execute("UPDATE job_items SET status='queued',received=0 WHERE status='downloading'")

    def channel(self):
        snapshot = self.store.get("active_snapshot")
        meta = self.store.one("SELECT * FROM snapshots WHERE id=?", (snapshot,)) if snapshot else None
        if not meta:
            return {"snapshotId": None, "title": "当前 Telegram 频道", "lastSync": None, "counts": {}}
        return {"snapshotId": snapshot, "title": meta["title"], "lastSync": self.store.get("last_sync"),
                "counts": dict(Counter(row["status"] for row in self.rows()))}

    def rows(self):
        snapshot = self.store.get("active_snapshot")
        if not snapshot:
            return []
        messages = self.store.all("SELECT * FROM messages WHERE snapshot_id=?", (snapshot,))
        links = self.store.all("""SELECT l.*,f.title,f.bytes,f.available FROM links l JOIN files f ON f.id=l.file_id
            WHERE f.available=1""")
        by_key = {}
        for link in links:
            by_key.setdefault((link["channel_id"], link["message_id"], link["media_id"]), []).append(link)
        latest = {}
        for item in self.store.all("""SELECT i.*,j.status job_status,j.created_at,j.snapshot_id FROM job_items i
                JOIN jobs j ON j.id=i.job_id ORDER BY j.created_at DESC"""):
            if item["snapshot_id"] == snapshot:
                latest.setdefault(item["message_id"], item)
        legacy = {r["message_id"]: r["status"] for r in self.store.all(
            "SELECT * FROM legacy_marks WHERE snapshot_id=?", (snapshot,))}
        result = []
        for msg in messages:
            candidates = by_key.get((msg["channel_id"], msg["id"], msg["media_id"] or ""), [])
            verified = next((l for l in candidates if l["confidence"] == "verified"), None)
            item = latest.get(msg["id"], {})
            state = item.get("status")
            if verified:
                status = "downloaded"
            elif state == "downloading":
                status = "downloading"
            elif state == "queued" and item.get("job_status") in ("queued", "running", "waiting", "paused"):
                status = "queued"
            elif state == "failed":
                status = "failed"
            elif candidates or state == "review":
                status = "review"
            else:
                status = legacy.get(msg["id"], "missing")
            result.append({"id": msg["id"], "channelId": msg["channel_id"], "mediaId": msg["media_id"], "kind": msg["kind"],
                           "date": msg["sent_at"], "caption": msg["caption"], "name": msg["name"],
                           "bytes": msg["expected_bytes"], "status": status,
                           "fileId": verified["file_id"] if verified else None,
                           "reason": item.get("error") or next((l["reason"] for l in candidates
                                                               if l["confidence"] != "verified"), None),
                           "candidates": [{"id": l["file_id"], "title": l["title"], "bytes": l["bytes"]}
                                          for l in candidates if l["confidence"] != "verified"]})
        return result

    def listing(self, kind, status, q, page, size):
        rows = self.rows()
        rows.sort(key=lambda r: (r["date"] or "", int(r["id"])), reverse=True)
        if kind != "all":
            rows = [r for r in rows if r["kind"] == kind]
        if status != "all":
            rows = [r for r in rows if r["status"] == status]
        if q.strip():
            term = q.strip().lower()
            rows = [r for r in rows if term in " ".join(str(r.get(k) or "") for k in ("id", "name", "caption")).lower()]
        return {"total": len(rows), "page": page, "pageSize": size,
                "items": rows[(page - 1) * size:page * size], "snapshotId": self.store.get("active_snapshot")}

    def detail(self, job_id):
        row = self.store.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not row:
            raise MediaError("not_found", "任务不存在", 404)
        items = self.store.all("SELECT * FROM job_items WHERE job_id=? ORDER BY ordinal", (job_id,))
        counts = Counter(i["status"] for i in items)
        completed = counts["success"] + counts["skipped"]
        return {"id": row["id"], "type": row["type"], "status": row["status"], "snapshotId": row["snapshot_id"],
                "createdAt": row["created_at"], "error": row["error"], "retryAt": row["retry_at"],
                "total": len(items), "completed": completed, "failed": counts["failed"],
                "review": counts["review"], "remaining": len(items) - completed,
                "scanned": row["received"] if row["type"] in ("sync", "allVideos") and not row["current_id"] else None,
                "current": {"messageId": row["current_id"], "receivedBytes": row["received"],
                            "totalBytes": row["total_bytes"], "bytesPerSecond": row["speed"]}
                           if row["current_id"] else None,
                "items": [{"id": i["message_id"], "status": i["status"], "attempts": i["attempts"],
                           "error": i["error"]} for i in items]}

    def active(self):
        row = self.store.one("""SELECT id FROM jobs WHERE type<>'scan' AND status IN ('queued','running','waiting','paused')
                              ORDER BY created_at DESC LIMIT 1""")
        return self.detail(row["id"]) if row else None

    def latest(self):
        row = self.store.one("SELECT id FROM jobs WHERE type<>'scan' ORDER BY created_at DESC LIMIT 1")
        return self.detail(row["id"]) if row else None

    def _check(self, request_id, telegram=True):
        existing = self.store.one("SELECT id FROM jobs WHERE request_id=?", (request_id,))
        if existing:
            return existing["id"]
        if telegram and not self.bridge.owned:
            raise MediaError("takeover", "请等待旧看板退出并显式接管", 409)
        active = self.active()
        if active:
            raise MediaError("busy", "已有频道任务，请先处理当前任务", 409)
        return None

    def submit(self, request_id, kind, snapshot=None, ids=None, include=False):
        existing = self._check(request_id)
        if existing:
            return self.detail(existing)
        self.volume.require()
        job_id = uid()
        items = []
        if kind == "selected":
            if snapshot != self.store.get("active_snapshot") or not snapshot:
                raise MediaError("snapshot", "频道快照已变化，请刷新后选择", 409)
            by_id = {r["id"]: r for r in self.rows()}
            wanted = list(dict.fromkeys(ids or []))
            if not wanted or any(mid not in by_id or by_id[mid]["status"] not in
                                 (("missing", "failed", "review") if include else ("missing", "failed"))
                                 for mid in wanted):
                raise MediaError("selection", "所选消息已变化或需要核对，请刷新", 409)
            items = sorted((by_id[mid] for mid in wanted),
                           key=lambda r: (r["date"] or "", int(r["id"])), reverse=True)
        if kind == "allVideos":
            # 只授权预览中已知的待核对消息，后续同步出现的新候选不会被自动下载。
            if include and snapshot != self.store.get("active_snapshot"):
                raise MediaError("snapshot", "频道快照已变化，请重新确认", 409)
        approved = {r["id"]: r["mediaId"] for r in self.rows() if r["status"] == "review"} if kind == "allVideos" and include else {}
        with self.store.write() as con:
            con.execute("INSERT INTO jobs(id,request_id,type,status,snapshot_id,created_at,approved) VALUES(?,?,?,'queued',?,?,?)",
                        (job_id, request_id, kind, None if kind == "allVideos" else snapshot, now(), json.dumps(approved)))
            for n, item in enumerate(items):
                con.execute("INSERT INTO job_items(job_id,message_id,media_id,ordinal,status,expected,separate) VALUES(?,?,?,?,'queued',?,?)",
                            (job_id, item["id"], item["mediaId"], n, item["bytes"], int(item["status"] == "review")))
        self._launch(job_id, approved)
        return self.detail(job_id)

    def scan_submit(self, request_id):
        existing = self.store.one("SELECT id FROM jobs WHERE request_id=?", (request_id,))
        if existing:
            return self.detail(existing["id"])
        self.volume.require()
        active = self.store.one("SELECT id FROM jobs WHERE type='scan' AND status IN ('queued','running')")
        if active:
            return self.detail(active["id"])
        job_id = uid()
        with self.store.write() as con:
            con.execute("INSERT INTO jobs(id,request_id,type,status,created_at) VALUES(?,?,'scan','queued',?)",
                        (job_id, request_id, now()))
        self._launch(job_id, {})
        return self.detail(job_id)

    def _launch(self, job_id, approved):
        job = self.store.one("SELECT type FROM jobs WHERE id=?", (job_id,))
        task = asyncio.create_task(self._run(job_id, approved))
        if job["type"] == "scan":
            self.scan_task = task
        else:
            self.task_id = job_id
            self.task = task

    def _update(self, job_id, **values):
        allowed = {"status", "snapshot_id", "finished_at", "error", "current_id", "received",
                   "total_bytes", "speed", "retry_at"}
        if not values or not set(values).issubset(allowed):
            raise ValueError("invalid update")
        with self.store.write() as con:
            con.execute("UPDATE jobs SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
                        (*values.values(), job_id))

    def _item(self, job_id, mid, status, error=None):
        with self.store.write() as con:
            con.execute("UPDATE job_items SET status=?,error=? WHERE job_id=? AND message_id=?",
                        (status, error, job_id, mid))

    async def _run(self, job_id, approved):
        job = self.store.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        try:
            self._update(job_id, status="running", error=None, retry_at=None)
            if job["type"] == "scan":
                await asyncio.to_thread(self.library.scan)
            else:
                async with self.telegram_factory(self.bridge) as tg:
                    if job["type"] == "sync" or (job["type"] == "allVideos" and not job["snapshot_id"]):
                        await self._sync(job_id, tg)
                    if job["type"] == "allVideos" and not job["queue_ready"]:
                        self._build_all(job_id, json.loads(job["approved"] or "{}"))
                    if job["type"] in ("selected", "allVideos"):
                        await self._download(job_id, tg)
            self._update(job_id, status="finished", finished_at=now(), current_id=None, speed=None, retry_at=None)
        except asyncio.CancelledError:
            with self.store.write() as con:
                con.execute("UPDATE job_items SET status='queued',received=0 WHERE job_id=? AND status='downloading'", (job_id,))
            self._update(job_id, status="paused", current_id=None, speed=None, retry_at=None,
                         error="任务已暂停")
            raise
        except MediaError as exc:
            self._update(job_id, status="paused" if exc.code in ("offline", "space", "authorization", "connection") else "failed",
                         error=exc.message, current_id=None, speed=None, retry_at=None)
        except Exception:
            message = "扫描失败，请检查外置盘权限" if job["type"] == "scan" else "频道连接失败，请检查代理和登录后恢复"
            self._update(job_id, status="paused", error=message,
                         current_id=None, speed=None, retry_at=None)

    async def _sync(self, job_id, tg):
        saved = self.store.get("channel_id")
        if saved and saved != tg.channel_id:
            raise MediaError("channel", "频道身份与本地记录不一致，已停止同步", 409)
        snapshot = uid()
        batch = []
        count = 0

        def flush():
            if batch:
                with self.store.write() as con:
                    con.executemany("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)", batch)
                batch.clear()

        async for item in tg.messages():
            batch.append((snapshot, item["id"], tg.channel_id, item["media_id"], item.get("grouped_id"),
                          item.get("sent_at"), item.get("caption") or "", item["kind"], item.get("name"),
                          item.get("expected_bytes")))
            count += 1
            if len(batch) >= 100:
                flush()
                self._update(job_id, received=count)
        flush()
        if not count:
            raise MediaError("empty_channel", "频道返回零条媒体，请检查访问权限；原快照已保留", 409)
        with self.store.write() as con:
            con.execute("INSERT INTO snapshots VALUES(?,?,?,?)", (snapshot, tg.channel_id, tg.title, now()))
            self.store.put(con, "active_snapshot", snapshot)
            self.store.put(con, "channel_id", tg.channel_id)
            self.store.put(con, "last_sync", now())
        self._update(job_id, snapshot_id=snapshot, received=0)
        self.library.reconcile()

    def _build_all(self, job_id, approved):
        self.library.reconcile()
        rows = [r for r in self.rows() if r["kind"] == "video" and
                (r["status"] in ("missing", "failed") or
                 (r["status"] == "review" and approved.get(r["id"]) == r["mediaId"]))]
        rows.sort(key=lambda r: (r["date"] or "", int(r["id"])), reverse=True)
        with self.store.write() as con:
            for n, r in enumerate(rows):
                con.execute("INSERT INTO job_items(job_id,message_id,media_id,ordinal,status,expected,separate) VALUES(?,?,?,?,'queued',?,?)",
                            (job_id, r["id"], r["mediaId"], n, r["bytes"], int(r["status"] == "review")))
            con.execute("UPDATE jobs SET queue_ready=1 WHERE id=?", (job_id,))

    def _recover_published(self, channel_id, current):
        if not current.get("expected_bytes"):
            return False
        mid = str(current["id"])
        if not mid.isdigit():
            return False
        suffix = extension(current)
        relative = f"dashboard_downloads/{mid}/media{suffix}"
        try:
            handle = self.volume.open_file(relative)
        except MediaError as exc:
            if exc.code in ("missing", "path"):
                return False
            raise
        try:
            verify_file(handle, current)
        except MediaError:
            return False
        finally:
            handle.close()
        self.library.register(relative, current, channel_id)
        return True

    async def _download(self, job_id, tg):
        attempt = 0
        while attempt <= len(self.delays):
            restarted = False
            items = self.store.all("""SELECT * FROM job_items WHERE job_id=? AND status IN ('queued','failed')
                                      ORDER BY ordinal""", (job_id,))
            for item in items:
                mid = item["message_id"]
                self.volume.require()
                snapshot = self.store.get("active_snapshot")
                current = self.store.one("""SELECT m.*,EXISTS(SELECT 1 FROM links l JOIN files f ON f.id=l.file_id
                    WHERE l.channel_id=m.channel_id AND l.message_id=m.id AND l.media_id=COALESCE(m.media_id,'')
                    AND l.confidence='verified' AND f.available=1) verified
                    FROM messages m WHERE m.snapshot_id=? AND m.id=?""", (snapshot, mid))
                if not current or current["media_id"] != item["media_id"]:
                    self._item(job_id, mid, "review", "消息已变化，请重新同步")
                    continue
                if current["verified"] or (not item["separate"] and self._recover_published(tg.channel_id, current)):
                    self._item(job_id, mid, "skipped")
                    continue
                with self.store.write() as con:
                    con.execute("""UPDATE job_items SET status='downloading',attempts=attempts+1,received=0,error=NULL
                                   WHERE job_id=? AND message_id=?""", (job_id, mid))
                self._update(job_id, current_id=mid, received=0, total_bytes=item["expected"], speed=None)
                try:
                    await self._one(job_id, tg, item, bool(item["separate"]))
                except MediaError as exc:
                    if exc.code in ("offline", "space", "connection", "authorization"):
                        self._item(job_id, mid, "queued")
                        raise
                    self._item(job_id, mid, "review" if exc.code in ("conflict", "changed", "integrity") else "failed",
                               exc.message)
                except (ConnectionError, TimeoutError):
                    self._item(job_id, mid, "queued")
                    raise MediaError("connection", "频道连接中断，请检查代理后恢复", 503)
                except OSError:
                    self._item(job_id, mid, "queued")
                    raise MediaError("offline", "磁盘写入失败，请检查外置盘", 503)
                except Exception as exc:
                    seconds = getattr(exc, "seconds", None)
                    if type(exc).__name__ in ("AuthKeyUnregisteredError", "SessionRevokedError", "AuthKeyDuplicatedError"):
                        self._item(job_id, mid, "queued")
                        raise MediaError("authorization", "Telegram 会话已失效，请检查登录", 503)
                    if type(exc).__name__ == "FloodWaitError" and isinstance(seconds, int):
                        self._item(job_id, mid, "queued")
                        await self._wait(job_id, seconds)
                        restarted = True
                        break
                    self._item(job_id, mid, "failed", "传输失败，可重试")
                self._update(job_id, current_id=None, speed=None)
            if restarted:
                continue
            failed = self.store.one("SELECT COUNT(*) n FROM job_items WHERE job_id=? AND status='failed'", (job_id,))["n"]
            if not failed or attempt == len(self.delays):
                break
            await self._wait(job_id, self.delays[attempt])
            attempt += 1

    async def _wait(self, job_id, seconds):
        at = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
        self._update(job_id, status="waiting", retry_at=at, speed=None)
        await asyncio.sleep(seconds)
        self._update(job_id, status="running", retry_at=None)

    async def _one(self, job_id, tg, item, separate):
        message, info = await tg.fetch(item["message_id"])
        if not info or info["media_id"] != item["media_id"]:
            raise MediaError("changed", "消息媒体已变化，请重新同步", 409)
        directory, handle, part, final, root_fd = open_destination(self.volume, info, separate)
        samples = deque()
        last = 0.0
        unknown_size = not info.get("expected_bytes")

        def progress(received, total):
            nonlocal last
            clock = time.monotonic()
            samples.append((clock, received))
            while len(samples) > 1 and samples[0][0] < clock - 5:
                samples.popleft()
            if clock - last >= 1 or received == total:
                self.volume.require()
                if unknown_size or not total:
                    free = shutil.disk_usage(self.volume.root).free
                    reserve = 32 * 1024 ** 2
                    if free < reserve:
                        raise MediaError("space", f"磁盘空间不足，缺少约 {(reserve - free) / 1024 ** 2:.1f} MiB", 503)
                elapsed = clock - samples[0][0]
                speed = (received - samples[0][1]) / elapsed if elapsed > 0 else 0
                self._update(job_id, received=received, total_bytes=total or None, speed=speed)
                last = clock
        try:
            await tg.transfer(message, handle, progress)
            relative = publish(self.volume, info, directory, handle, part, final)
            self.library.register(relative, info, tg.channel_id)
            self._item(job_id, item["message_id"], "success")
        finally:
            handle.close()
            os.close(directory)
            os.close(root_fd)

    async def action(self, job_id, action):
        job = self.store.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise MediaError("not_found", "任务不存在", 404)
        if action == "pause":
            if job["type"] == "scan":
                raise MediaError("status", "扫描正在安全完成，无法暂停", 409)
            if self.task_id != job_id or not self.task or self.task.done():
                raise MediaError("status", "任务当前无法暂停", 409)
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self._update(job_id, status="paused", error="任务已暂停", current_id=None, speed=None)
        else:
            if not self.bridge.owned and job["type"] != "scan":
                raise MediaError("takeover", "请先接管频道", 409)
            active = self.active()
            if active and active["id"] != job_id:
                raise MediaError("busy", "已有任务，请先处理", 409)
            if self.task and not self.task.done():
                raise MediaError("busy", "任务正在运行", 409)
            self.volume.require()
            if action == "retry":
                if job["status"] != "finished":
                    raise MediaError("status", "仅已结束任务可重试", 409)
                with self.store.write() as con:
                    changed = con.execute("""UPDATE job_items SET status='queued',attempts=0,error=NULL
                                             WHERE job_id=? AND status='failed'""", (job_id,)).rowcount
                    if not changed:
                        raise MediaError("status", "没有可重试的失败项", 409)
            elif job["status"] != "paused":
                raise MediaError("status", "任务未暂停", 409)
            with self.store.write() as con:
                con.execute("UPDATE job_items SET status='queued',received=0 WHERE job_id=? AND status='downloading'", (job_id,))
            self._update(job_id, status="queued", error=None, finished_at=None)
            self._launch(job_id, {})
        return self.detail(job_id)

    async def close(self):
        if self.scan_task and not self.scan_task.done():
            await self.scan_task
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
