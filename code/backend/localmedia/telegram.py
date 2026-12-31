import asyncio
import ctypes
import errno
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from .library import timestamp
from .volume import MediaError, PHOTO, VIDEO


def describe(message):
    if not message:
        return None
    photo = getattr(message, "photo", None)
    document = getattr(message, "document", None)
    name = None
    if photo:
        sizes = [getattr(s, "size", 0) or 0 for s in getattr(photo, "sizes", [])]
        size = max(sizes, default=0) or None
        kind, media_id = "photo", str(photo.id)
    elif document:
        attrs = getattr(document, "attributes", [])
        mime = getattr(document, "mime_type", "") or ""
        video = mime.startswith("video/") or any(type(a).__name__ == "DocumentAttributeVideo" for a in attrs)
        if not video and not mime.startswith("image/"):
            return None
        name = next((a.file_name for a in attrs if type(a).__name__ == "DocumentAttributeFilename"), None)
        kind, media_id, size = ("video" if video else "photo"), str(document.id), document.size
    else:
        return None
    return {"id": str(message.id), "media_id": media_id, "grouped_id": str(message.grouped_id) if message.grouped_id else None,
            "sent_at": timestamp(message.date), "caption": message.message or "", "kind": kind,
            "name": name, "expected_bytes": size}


class Telegram:
    """仅在取得旧程序互斥锁后创建客户端。"""

    def __init__(self, bridge):
        self.bridge = bridge
        self.client = None
        self.channel = None
        self.channel_id = None
        self.title = None

    async def __aenter__(self):
        self.client, configured = self.bridge.client()
        try:
            await self.client.connect()
            if not await self.client.is_user_authorized():
                raise MediaError("authorization", "Telegram 会话已失效，请在原程序检查登录", 503)
            self.channel = await self.client.get_entity(configured)
            self.channel_id = str(self.channel.id)
            self.title = getattr(self.channel, "title", None) or "当前 Telegram 频道"
            return self
        except BaseException:
            await self.client.disconnect()
            raise

    async def __aexit__(self, *args):
        await self.client.disconnect()

    async def messages(self):
        async for message in self.client.iter_messages(self.channel, limit=None):
            item = describe(message)
            if item:
                yield item

    async def fetch(self, mid):
        message = await self.client.get_messages(self.channel, ids=int(mid))
        return message, describe(message)

    async def transfer(self, message, handle, progress):
        await self.client.download_media(message, file=handle, progress_callback=progress)


def extension(item):
    suffix = Path(item.get("name") or "").suffix.lower()
    allowed = VIDEO if item["kind"] == "video" else PHOTO
    if suffix in allowed:
        return suffix
    return ".mp4" if item["kind"] == "video" else ".jpg"


def open_destination(volume, item, separate=False):
    """通过目录描述符创建临时文件，正式文件以不覆盖的硬链接发布。"""
    volume.require(bind=True)
    mid = str(item["id"])
    if not mid.isdigit():
        raise MediaError("message", "消息编号无效")
    expected = item.get("expected_bytes") or 0
    needed = expected + 32 * 1024 ** 2
    free = shutil.disk_usage(volume.root).free
    if free < needed:
        gap = (needed - free) / 1024 ** 2
        raise MediaError("space", f"磁盘空间不足，缺少约 {gap:.1f} MiB", 503)
    root_fd = volume.open_root()
    directory = root_fd
    try:
        device = os.fstat(root_fd).st_dev
        for name in ("dashboard_downloads", mid):
            try:
                os.mkdir(name, dir_fd=directory)
            except FileExistsError:
                pass
            next_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            if directory != root_fd:
                os.close(directory)
            directory = next_fd
            if os.fstat(directory).st_dev != device:
                raise MediaError("path", "目标目录不在已验证卷中", 403)
        suffix = extension(item)
        final = "media" + ("-" + uuid.uuid4().hex[:12] if separate else "") + suffix
        try:
            os.stat(final, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise MediaError("conflict", "目标文件已存在，请核对", 409)
        part = "." + final + "." + uuid.uuid4().hex + ".part"
        fd = os.open(part, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        return directory, os.fdopen(fd, "w+b"), part, final, root_fd
    except BaseException:
        if directory != root_fd:
            os.close(directory)
        os.close(root_fd)
        raise


def verify_file(handle, item):
    size = os.fstat(handle.fileno()).st_size
    expected = item.get("expected_bytes")
    if not size or (expected and size != expected):
        raise MediaError("integrity", "文件大小校验失败", 409)
    handle.seek(0)
    if item["kind"] == "photo":
        from PIL import Image
        try:
            with Image.open(handle) as image:
                image.verify()
        except Exception as exc:
            raise MediaError("integrity", "图片无法解码", 409) from exc
    else:
        try:
            suffix = extension(item)
            container = "mov" if suffix in (".mp4", ".mov", ".m4v") else "matroska" if suffix in (".mkv", ".webm") else "avi"
            result = subprocess.run(
                ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-f", container,
                 "-show_entries", "stream=codec_type", "-of", "csv=p=0", "/dev/fd/" + str(handle.fileno())],
                pass_fds=(handle.fileno(),), capture_output=True, timeout=30,
            )
            if result.returncode or b"video" not in result.stdout:
                raise MediaError("integrity", "视频无法读取", 409)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MediaError("probe", "请安装 FFprobe 后重试", 503) from exc


def publish(volume, item, directory, handle, part, final):
    volume.require()
    handle.flush()
    os.fsync(handle.fileno())
    verify_file(handle, item)
    volume.require()
    try:
        rename_exclusive(directory, part, final)
    except FileExistsError as exc:
        raise MediaError("conflict", "目标文件已存在，请核对", 409) from exc
    os.fsync(directory)
    return "dashboard_downloads/" + str(item["id"]) + "/" + final


def rename_exclusive(directory, source, target):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin" and hasattr(libc, "renameatx_np"):
        result = libc.renameatx_np(directory, os.fsencode(source), directory, os.fsencode(target), 4)
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(directory, os.fsencode(source), directory, os.fsencode(target), 1)
    else:
        result = -1
        ctypes.set_errno(errno.ENOSYS)
    if result == 0:
        return
    error = ctypes.get_errno()
    if error in (errno.ENOSYS, errno.ENOTSUP, errno.EINVAL):
        os.link(source, target, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        os.unlink(source, dir_fd=directory)
        return
    raise OSError(error, os.strerror(error))
