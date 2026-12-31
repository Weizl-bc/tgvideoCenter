import argparse
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import urllib.error
import urllib.request
from collections import Counter
from contextlib import closing
from pathlib import Path

from .config import Settings
from .legacy import LegacyBridge
from .volume import MediaError, kind_of, volume_id


def request(path, body=None, token=None):
    headers = {}
    if body is not None:
        headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8765",
                   "X-Local-Token": token or ""}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("http://127.0.0.1:8765/api/v1" + path, data=data, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=5) as response:
        return json.load(response)


def diagnose(settings):
    print("Python:", sys.version.split()[0], "SQLite:", sqlite3.sqlite_version)
    for name in ("fastapi", "uvicorn", "telethon", "socks", "PIL"):
        print(name + ":", "可用" if importlib.util.find_spec(name) else "缺失")
    for name in ("ffmpeg", "ffprobe", "node", "npm"):
        print(name + ":", "可用" if shutil.which(name) else "缺失")
    try:
        volume_id(settings.media_root)
        print("媒体卷: 已验证，剩余 %.1f GiB" % (shutil.disk_usage(settings.media_root).free / 1024 ** 3))
    except (OSError, MediaError):
        print("媒体卷: 离线或身份无法验证")
    bridge = LegacyBridge(settings, None)
    print("旧看板:", "运行中" if bridge.discover() else "未发现监听")
    print("代理和登录状态将在显式接管后连接时检查。")


def scan_preview(settings):
    volume_id(settings.media_root)
    root_fd = os.open(settings.media_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        root_dev = os.fstat(root_fd).st_dev
        counts = Counter()
        total_bytes = Counter()

        def fail(error):
            raise error

        for _, dirs, names, directory_fd in os.fwalk(".", follow_symlinks=False, onerror=fail, dir_fd=root_fd):
            allowed_dirs = []
            for name in dirs:
                if name.startswith("."):
                    counts["hidden_dir"] += 1
                    continue
                info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    counts["symlink"] += 1
                elif stat.S_ISDIR(info.st_mode) and info.st_dev == root_dev:
                    allowed_dirs.append(name)
            dirs[:] = allowed_dirs
            for name in names:
                info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    counts["symlink"] += 1
                    continue
                if name.startswith("."):
                    counts["hidden_file"] += 1
                    continue
                if name.endswith(".part"):
                    counts["part"] += 1
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_dev != root_dev:
                    counts["other"] += 1
                    continue
                if info.st_size <= 0:
                    counts["zero"] += 1
                    continue
                kind = kind_of(Path(name))
                if kind:
                    counts[kind] += 1
                    total_bytes[kind] += info.st_size
                elif name.endswith(".json"):
                    counts["json"] += 1
                else:
                    counts["other"] += 1
    finally:
        os.close(root_fd)
    print("只读索引预览（不写入数据库）:")
    print(f"有效视频: {counts['video']} 个（{total_bytes['video'] / 1024 ** 3:.2f} GiB）")
    print(f"有效图片: {counts['photo']} 张（{total_bytes['photo'] / 1024 ** 2:.1f} MiB）")
    print(f"忽略项: .part {counts['part']}，零字节 {counts['zero']}，符号链接 {counts['symlink']}，隐藏文件 {counts['hidden_file']}，隐藏目录 {counts['hidden_dir']}，JSON {counts['json']}，其他 {counts['other']}")


def _local_station_summary(settings):
    if not settings.database.is_file() or settings.database.is_symlink():
        print("新站索引库: 尚未创建")
        return
    try:
        with closing(sqlite3.connect(settings.database.as_uri() + "?mode=ro", uri=True)) as con:
            files = con.execute("SELECT COUNT(*) FROM files WHERE available=1").fetchone()[0]
            active = con.execute("SELECT value FROM meta WHERE key='active_snapshot'").fetchone()
            last_sync = con.execute("SELECT value FROM meta WHERE key='last_sync'").fetchone()
        print(f"新站索引库: 在线文件 {files} 个，活动快照 {'有' if active else '无'}，最近同步 {last_sync[0] if last_sync else '尚无'}")
    except (OSError, sqlite3.Error):
        print("新站索引库: 暂不可读")


def legacy_preview(settings):
    root = settings.legacy_root
    items = [
        ("dashboard.py", (root / "dashboard.py").is_file()),
        ("dashboard.lock", (root / "dashboard.lock").is_file()),
        ("dashboard.sqlite3", (root / "dashboard.sqlite3").is_file()),
        ("a.session", (root / "a.session").is_file()),
    ]
    print("旧项目检查:", "，".join(f"{name}: {'存在' if ok else '缺失'}" for name, ok in items))
    bridge = LegacyBridge(settings, None)
    url = bridge.discover()
    if url:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url + "/api/state", timeout=4) as response:
                data = json.load(response)
            rows = [r for r in data.get("rows", []) if isinstance(r, dict) and r.get("current")]
            counts = Counter(str(r.get("kind")) for r in rows)
            statuses = Counter(str(r.get("status") or "未知") for r in rows)
            print("旧看板运行中，当前快照:", len(rows), "条")
            print("视频:", counts["视频"] + counts["video"], "图片:", counts["图片"] + counts["photo"] + counts["image"])
            print("状态:", "，".join(f"{k} {v}" for k, v in sorted(statuses.items())) or "无")
            print("任务:", "进行中" if data.get("state", {}).get("task") else "空闲")
            print("旧看板保持运行，新站仅只读观察，不接管会话。")
        except (OSError, ValueError, TypeError):
            print("旧看板状态暂不可读，请稍后重试。")
        _local_station_summary(settings)
        return
    print("未发现旧看板监听。已退出时可在新站显式接管并只读导入旧业务库。")
    db_path = root / "dashboard.sqlite3"
    if db_path.is_file() and not db_path.is_symlink():
        wal = Path(str(db_path) + "-wal")
        if wal.exists() and wal.stat().st_size:
            print("旧业务库存在未合并的 WAL 日志，请先正常退出旧程序后再导入。")
        else:
            try:
                with closing(sqlite3.connect(db_path.absolute().as_uri() + "?mode=ro&immutable=1", uri=True)) as con:
                    con.row_factory = sqlite3.Row
                    con.execute("PRAGMA query_only=ON")
                    meta = dict(con.execute("SELECT key,value FROM settings WHERE key IN ('sync_marker','last_sync')"))
                    marker = meta.get("sync_marker")
                    rows = con.execute("SELECT kind,status,seen FROM media").fetchall()
                current = [r for r in rows if marker and str(r["seen"]) == str(marker)]
                counts = Counter(str(r["kind"]) for r in current)
                statuses = Counter(str(r["status"] or "未知") for r in current)
                print(f"旧业务库预检: 同步标记 {'有' if marker else '无'}，最近同步 {meta.get('last_sync') or '尚无'}")
                print(f"当前快照: {len(current)} / 总记录 {len(rows)}（视频 {counts['视频'] + counts['video']}，图片 {counts['图片'] + counts['photo'] + counts['image']}）")
                print("状态:", "，".join(f"{k} {v}" for k, v in sorted(statuses.items())) or "无")
            except (OSError, sqlite3.Error):
                print("旧业务库暂不可读，请检查文件状态。")
    _local_station_summary(settings)


def prune(settings, confirm):
    directory = settings.covers
    if not directory.exists():
        print("没有缩略图缓存。")
        return
    volume_id(directory)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        entries = []
        for name in os.listdir(fd):
            if not re.fullmatch(r"[a-f0-9]{32}-[a-f0-9]{20}\.jpg", name):
                continue
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            import stat
            if stat.S_ISREG(info.st_mode):
                entries.append((info.st_atime_ns, name, info.st_size, info.st_ino))
        entries.sort()
        total = sum(item[2] for item in entries)
        remove = []
        for item in entries:
            if total <= settings.cache_limit:
                break
            remove.append(item)
            total -= item[2]
        print("专属缩略图:", len(entries), "张；超过上限需整理:", len(remove), "张")
        if not confirm:
            print("预览模式。使用 --confirm 仅删除上述超额缓存。")
            return
        for _, name, _, inode in remove:
            current = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if current.st_ino == inode:
                os.unlink(name, dir_fd=fd)
        print("缓存整理完成。")
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("diagnose", "legacy-preview", "scan", "prune"))
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    try:
        if args.action == "diagnose":
            diagnose(settings)
        elif args.action == "legacy-preview":
            legacy_preview(settings)
        elif args.action == "scan":
            if args.preview:
                scan_preview(settings)
            else:
                import uuid
                token = request("/session")["token"]
                result = request("/jobs/scan", {"requestId": str(uuid.uuid4())}, token)
                print("索引任务:", result["id"], result["status"])
        else:
            prune(settings, args.confirm)
    except (OSError, ValueError, KeyError, urllib.error.URLError, MediaError):
        print("操作未完成，请检查视频站运行状态、外置盘和项目环境。", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
