import fcntl
import importlib.util
import os
import re
import sqlite3
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from .library import sync_file_metadata, timestamp
from .storage import now
from .volume import MediaError


class LegacyBridge:
    """旧看板只读桥接；接管必须持有旧程序的同一把锁。"""

    def __init__(self, settings, store):
        self.settings = settings
        self.store = store
        self.lock_file = None
        self.last_seen = None
        self.last_state = None
        self.url = None
        self.running = False
        self.digest = None
        self.marks_digest = None
        self.guard = threading.RLock()

    @property
    def owned(self):
        return self.lock_file is not None

    def discover(self):
        if not self.settings.legacy_enabled:
            return None
        try:
            result = subprocess.run(["lsof", "-nP", "-a", "-iTCP", "-sTCP:LISTEN", "-Fpcn"],
                                    capture_output=True, text=True, timeout=4)
            if result.returncode not in (0, 1):
                return None
            pid = command = None
            for line in result.stdout.splitlines():
                if line.startswith("p"):
                    pid, command = line[1:], None
                elif line.startswith("c"):
                    command = line[1:]
                elif line.startswith("n127.0.0.1:") and pid and command and "python" in command.lower():
                    port = line.rsplit(":", 1)[-1]
                    if not port.isdigit():
                        continue
                    cwd = subprocess.run(["lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"],
                                         capture_output=True, text=True, timeout=3).stdout.splitlines()
                    if "n" + str(self.settings.legacy_root) in cwd:
                        return "http://127.0.0.1:" + port
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    def poll(self):
        with self.guard:
            if self.owned:
                return
            url = self.discover()
            self.url = url
            self.running = bool(url)
            if not url:
                return
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(url + "/api/state", timeout=3) as response:
                    import json
                    data = json.load(response)
                if not isinstance(data.get("rows"), list) or not isinstance(data.get("state"), dict):
                    return
                self.last_seen = now()
                state = data["state"]
                progress = str(state.get("progress") or "")
                percent = re.search(r"(\d+(?:\.\d+)?)\s*%", progress)
                speed = re.search(r"(\d+(?:\.\d+)?)\s*(?:MiB|MB)\s*[/／]\s*s", progress, re.I)
                count = re.search(r"(\d+)\s*[/／]\s*(\d+)", progress)
                self.last_state = {"active": bool(state.get("task")), "mounted": bool(data.get("mounted")),
                                   "percent": float(percent.group(1)) if percent else None,
                                   "speed": float(speed.group(1)) if speed else None,
                                   "done": int(count.group(1)) if count else None,
                                   "total": int(count.group(2)) if count else None}
                syncing = bool(state.get("task")) and any(word in progress.lower() for word in ("同步", "扫描", "sync"))
                if data.get("synced") and not syncing:
                    self.import_rows(data["rows"], state)
            except (OSError, ValueError, TypeError, urllib.error.URLError):
                pass

    def import_rows(self, rows, state):
        import hashlib
        import json
        current = [r for r in rows if isinstance(r, dict) and r.get("current")]
        if not current:
            return
        normalized = []
        for r in current:
            if not str(r.get("id", "")).isdigit():
                continue
            kind = {"video": "video", "photo": "photo", "image": "photo", "视频": "video", "图片": "photo"}.get(r.get("kind"))
            if not kind:
                continue
            raw_group = r.get("grouped_id") if r.get("grouped_id") not in (None, "") else r.get("group_id")
            group_id = str(raw_group).strip() if raw_group not in (None, "") else None
            normalized.append((str(r["id"]), kind, group_id, timestamp(r.get("date")), str(r.get("text") or ""),
                               r.get("name"), r.get("size") if isinstance(r.get("size"), int) else None))
        digest = hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        marks_digest = hashlib.sha256(json.dumps(
            [current, self.store.get("last_scan")], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if digest == self.digest and marks_digest == self.marks_digest:
            return
        snapshot = "legacy-" + digest[:24]
        with self.store.write() as con:
            if digest != self.digest:
                con.execute("INSERT OR IGNORE INTO snapshots VALUES(?,?,?,?)",
                            (snapshot, "legacy", "当前 Telegram 频道", timestamp(state.get("last_sync"), now())))
                con.executemany("INSERT OR REPLACE INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)",
                                [(snapshot, mid, "legacy", "", gid, date, text, kind, name, size)
                                 for mid, kind, gid, date, text, name, size in normalized])
                self.store.put(con, "active_snapshot", snapshot)
                self.store.put(con, "last_sync", timestamp(state.get("last_sync"), now()))
            mapping = {"下载失败": "failed", "下载中": "downloading", "待核对": "review"}
            files = {f["relative_path"]: f for f in self.store.all(
                "SELECT id,relative_path,kind,bytes FROM files WHERE available=1")}
            for row in current:
                mid = str(row.get("id", ""))
                if not mid.isdigit():
                    continue
                status = mapping.get(row.get("status"), "missing")
                raw_path = row.get("path")
                if isinstance(raw_path, str) and raw_path:
                    try:
                        relative = str(Path(raw_path).relative_to(self.settings.media_root.absolute()))
                        if ".." in Path(relative).parts or Path(relative).is_absolute():
                            continue
                        verified_hint = row.get("status") == "已下载" and bool(row.get("size"))
                        con.execute("INSERT OR REPLACE INTO legacy_refs VALUES(?,?,?,?)",
                                    (snapshot, mid, relative, int(verified_hint)))
                        f = files.get(relative)
                        if f and f["kind"] == {"视频": "video", "图片": "photo", "image": "photo"}.get(row.get("kind"), row.get("kind")):
                            verified = row.get("status") == "已下载" and bool(row.get("size")) and f["bytes"] == row["size"]
                            con.execute("INSERT OR IGNORE INTO links VALUES(?,?,?,?,?,?,?,NULL)",
                                        ("legacy", mid, "", f["id"], "legacy", "verified" if verified else "candidate",
                                         "旧看板记录与文件大小匹配" if verified else "旧看板文件需要核对"))
                    except ValueError:
                        pass
                con.execute("INSERT OR REPLACE INTO legacy_marks VALUES(?,?,?)", (snapshot, mid, status))
            sync_file_metadata(con, self.store, snapshot)
        self.digest = digest
        self.marks_digest = marks_digest

    def import_database(self):
        """接管后只读导入旧业务库；存在 WAL 时拒绝读取不完整快照。"""
        if not self.owned:
            raise MediaError("takeover", "请先接管频道", 409)
        if self.store.get("channel_id"):
            return {"imported": False, "reason": "已有新站频道快照"}
        path = self.settings.legacy_root / "dashboard.sqlite3"
        if not path.is_file() or path.is_symlink():
            return {"imported": False, "reason": "未找到旧业务库"}
        wal = Path(str(path) + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise MediaError("legacy_wal", "旧业务库仍有未合并的日志，请先正常退出旧程序", 409)
        try:
            with sqlite3.connect(path.absolute().as_uri() + "?mode=ro&immutable=1", uri=True) as con:
                con.row_factory = sqlite3.Row
                con.execute("PRAGMA query_only=ON")
                settings = dict(con.execute("SELECT key,value FROM settings WHERE key IN ('sync_marker','last_sync')"))
                marker = settings.get("sync_marker")
                if not marker:
                    return {"imported": False, "reason": "旧业务库没有成功同步记录"}
                rows = [dict(r) for r in con.execute(
                    "SELECT id,kind,date,text,name,size,path,status,seen FROM media")]
                for row in rows:
                    row["current"] = str(row.get("seen")) == str(marker)
            self.import_rows(rows, {"last_sync": settings.get("last_sync")})
            return {"imported": True, "count": sum(bool(r["current"]) for r in rows)}
        except (OSError, sqlite3.Error) as exc:
            raise MediaError("legacy_database", "旧业务库无法只读导入，请检查版本", 409) from exc

    def acquire(self):
        with self.guard:
            if self.owned:
                return
            if not self.settings.legacy_enabled:
                raise MediaError("legacy", "未配置旧程序交接", 409)
            if self.discover():
                raise MediaError("legacy_running", "旧看板仍在运行，请等待退出", 409)
            lock_path = self.settings.legacy_root / "dashboard.lock"
            try:
                fd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW)
                handle = os.fdopen(fd, "rb")
            except OSError as exc:
                raise MediaError("legacy_lock", "找不到旧程序互斥锁，无法安全接管", 409) from exc
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                handle.close()
                raise MediaError("legacy_running", "旧程序仍持有互斥锁", 409) from exc
            if not importlib.util.find_spec("telethon") or not importlib.util.find_spec("socks"):
                handle.close()
                raise MediaError("telegram_dependency", "请先安装 Telegram 依赖", 503)
            self.lock_file = handle
            self.url = None
            self.running = False

    def release(self):
        with self.guard:
            if self.lock_file:
                fcntl.flock(self.lock_file, fcntl.LOCK_UN)
                self.lock_file.close()
                self.lock_file = None

    def client(self):
        if not self.owned:
            raise MediaError("takeover", "请先显式接管频道", 409)
        # 使用原程序的客户端工厂，旧会话数据库只读打开；业务数据始终写入新库。
        import telethon
        from telethon.sessions import SQLiteSession

        class ReadOnlySession(SQLiteSession):
            def _cursor(self):
                if self._conn is None:
                    self._conn = sqlite3.connect(Path(self.filename).as_uri() + "?mode=ro&immutable=1",
                                                 uri=True, check_same_thread=False)
                    self._conn.execute("PRAGMA query_only=ON")
                return self._conn.cursor()

            def _update_session_table(self):
                pass

            def process_entities(self, tlo):
                pass

            def set_update_state(self, entity_id, state):
                pass

            def cache_file(self, md5_digest, file_size, instance):
                pass

            def save(self):
                pass

        original_client = telethon.TelegramClient

        def create(session, *args, **kwargs):
            path = Path(str(session) + ("" if str(session).endswith(".session") else ".session"))
            root = self.settings.legacy_root.resolve()
            if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
                raise MediaError("session", "旧会话文件不可用", 503)
            return original_client(ReadOnlySession(str(path.resolve())), *args, **kwargs)

        source = self.settings.legacy_root / "dashboard.py"
        spec = importlib.util.spec_from_file_location("_tgvideo_legacy_dashboard", source)
        if spec is None or spec.loader is None:
            raise MediaError("legacy", "旧客户端工厂不可用", 503)
        module = importlib.util.module_from_spec(spec)
        previous = sys.dont_write_bytecode
        try:
            sys.dont_write_bytecode = True
            spec.loader.exec_module(module)
            with patch.object(telethon, "TelegramClient", create):
                client = module.client_create()
            channel = module.config()["channel_username"]
            return client, channel
        finally:
            sys.dont_write_bytecode = previous

    def state(self):
        return {"owned": self.owned, "running": self.running, "url": self.url,
                "lastSeen": self.last_seen, "task": self.last_state}
