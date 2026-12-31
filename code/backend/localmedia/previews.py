import os
import re
import stat
import subprocess
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageOps

from .volume import MediaError
from .storage import now

_COVER_NAME = re.compile(r"[a-f0-9]{32}-[a-f0-9]{20}\.jpg")


class Previews:
    def __init__(self, library, directory: Path, limit: int):
        self.library = library
        self.directory = directory
        self.limit = limit
        self.directory.mkdir(parents=True, exist_ok=True)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="covers")
        self.lock = threading.Lock()
        self.pending = set()
        self.failed = {}
        self.memory = OrderedDict()
        self.memory_bytes = 0

    def request(self, fid):
        row = self.library.file(fid)
        key = fid + "-" + row["version"]
        path = self.directory / (key + ".jpg")
        with self.lock:
            if key in self.memory:
                self.memory.move_to_end(key)
                return self.memory[key]
        if path.is_file() and not path.is_symlink():
            try:
                data = path.read_bytes()
                os.utime(path, None)
                with self.lock:
                    if key not in self.memory:
                        self.memory[key] = data
                        self.memory_bytes += len(data)
                    while self.memory_bytes > min(self.limit, 64 * 1024 ** 2) and self.memory:
                        _, removed = self.memory.popitem(last=False)
                        self.memory_bytes -= len(removed)
                return data
            except OSError:
                pass
        with self.lock:
            if key in self.failed and time.monotonic() - self.failed[key] < 10:
                raise MediaError("cover", "缩略图生成失败", 422)
            self.failed.pop(key, None)
            if key not in self.pending:
                self.pending.add(key)
                self.pool.submit(self._generate, fid, key, path)
        return None

    def _evict(self, needed: int) -> None:
        if self.limit <= 0 or needed > self.limit:
            raise OSError("cache limit exceeded")
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            entries = []
            for name in os.listdir(fd):
                if not _COVER_NAME.fullmatch(name):
                    continue
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    entries.append((info.st_atime_ns, name, info.st_size, info.st_ino))
            entries.sort()
            total = sum(item[2] for item in entries)
            for _, name, size, inode in entries:
                if total + needed <= self.limit:
                    break
                try:
                    current = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISREG(current.st_mode) and current.st_ino == inode:
                        os.unlink(name, dir_fd=fd)
                        total -= size
                except FileNotFoundError:
                    total -= size
            if total + needed > self.limit:
                raise OSError("cache full")
        finally:
            os.close(fd)

    def _generate(self, fid, key, path):
        temporary = path.with_suffix(".tmp")
        try:
            row, handle = self.library.open(fid)
            with handle:
                if row["kind"] == "photo":
                    with Image.open(handle) as image:
                        image = ImageOps.exif_transpose(image)
                        image.thumbnail((480, 480))
                        image = image.convert("RGB")
                else:
                    fd = handle.fileno()
                    source = "/dev/fd/" + str(fd)
                    options = ["-protocol_whitelist", "file,pipe"]
                    if Path(row["relative_path"]).suffix.lower() in (".mp4", ".mov", ".m4v"):
                        options += ["-f", "mov", "-enable_drefs", "0"]
                    probe = subprocess.run(
                        ["ffprobe", "-v", "error", *options, "-show_streams", "-show_format", "-of", "json", source],
                        pass_fds=(fd,), capture_output=True, timeout=25, check=True,
                    )
                    import json
                    data = json.loads(probe.stdout)
                    stream = next(s for s in data.get("streams", []) if s.get("codec_type") == "video")
                    duration = float(data.get("format", {}).get("duration") or stream.get("duration") or 0)
                    with self.library.store.write() as con:
                        con.execute("UPDATE files SET duration_ms=?,codec=?,width=?,height=? WHERE id=? AND version=?",
                                    (int(duration * 1000), stream.get("codec_name"), stream.get("width"),
                                     stream.get("height"), fid, row["version"]))
                        self.library.store.put(con, "media_revision", now())
                    seek = min(max(duration * 0.1, 0), 30)
                    result = subprocess.run(
                        ["ffmpeg", "-v", "error", "-ss", str(seek), *options, "-i", source,
                         "-frames:v", "1", "-vf", "scale=480:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
                        pass_fds=(fd,), capture_output=True, timeout=40, check=True,
                    )
                    import io
                    with Image.open(io.BytesIO(result.stdout)) as image_file:
                        image = image_file.convert("RGB")
            temp_fd = os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(temp_fd, "wb") as out:
                image.save(out, "JPEG", quality=83)
                needed = out.tell()
            self._evict(needed)
            os.replace(temporary, path)
        except Exception:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            with self.lock:
                self.failed[key] = time.monotonic()
        finally:
            with self.lock:
                self.pending.discard(key)

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)
