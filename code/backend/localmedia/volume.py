import ctypes
import os
import plistlib
import stat
import subprocess
import sys
import threading
import time
import uuid
from functools import lru_cache
from pathlib import Path
from xml.parsers.expat import ExpatError


class MediaError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


VIDEO = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
PHOTO = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic"}

_VOLUMES_DIR = Path("/Volumes")
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_diskutil_cache = {}
_diskutil_lock = threading.Lock()


def kind_of(path: Path) -> str | None:
    suffix = path.suffix.lower()
    return "video" if suffix in VIDEO else "photo" if suffix in PHOTO else None


def _mac_mountpoint(root: Path) -> Path | None:
    if sys.platform != "darwin":
        return None
    try:
        parts = root.absolute().relative_to(_VOLUMES_DIR).parts
    except ValueError:
        return None
    if not parts or ".." in parts:
        raise MediaError("offline", "外置盘已断开", 503)
    return _VOLUMES_DIR / parts[0]


class _AttrList(ctypes.Structure):
    _fields_ = [
        ("bitmapcount", ctypes.c_uint16), ("reserved", ctypes.c_uint16),
        ("commonattr", ctypes.c_uint32), ("volattr", ctypes.c_uint32),
        ("dirattr", ctypes.c_uint32), ("fileattr", ctypes.c_uint32),
        ("forkattr", ctypes.c_uint32),
    ]


@lru_cache(maxsize=1)
def _get_fgetattrlist():
    function = ctypes.CDLL(None, use_errno=True).fgetattrlist
    function.argtypes = [ctypes.c_int, ctypes.POINTER(_AttrList), ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong]
    function.restype = ctypes.c_int
    return function


def _mac_volume_uuid(fd: int) -> str:
    # ATTR_VOL_INFO | ATTR_VOL_UUID. Read from the pinned mount, so a reused
    # device number cannot make a different disk inherit the cached identity.
    attributes = _AttrList(5, 0, 0, 0x80040000, 0, 0, 0)
    buffer = ctypes.create_string_buffer(20)
    try:
        if _get_fgetattrlist()(fd, ctypes.byref(attributes), buffer, len(buffer), 0) != 0:
            raise OSError(ctypes.get_errno(), "fgetattrlist failed")
        if int.from_bytes(buffer.raw[:4], sys.byteorder) != len(buffer):
            raise ValueError("invalid volume attributes")
        value = uuid.UUID(bytes=buffer.raw[4:20])
        if not value.int:
            raise ValueError("missing UUID")
        return str(value)
    except (OSError, AttributeError, ValueError) as exc:
        raise MediaError("volume_identity", "无法验证外置卷身份", 503) from exc


def _verify_diskutil(mount: Path, device: int, volume_uuid: str) -> str:
    key = (mount, device, volume_uuid)
    with _diskutil_lock:
        cached = _diskutil_cache.get(key)
        if cached is not None:
            if cached[0] is not None:
                return cached[0]
            if time.monotonic() < cached[1]:
                raise MediaError("volume_identity", "无法验证外置卷身份", 503)
        try:
            result = subprocess.run(
                ["/usr/sbin/diskutil", "info", "-plist", str(mount)],
                capture_output=True, timeout=5, check=True,
            )
            data = plistlib.loads(result.stdout)
            if not isinstance(data, dict) or data.get("Mounted", True) is not True:
                raise ValueError("volume not mounted")
            mount_path = data.get("MountPoint")
            if not isinstance(mount_path, str) or not os.path.isabs(mount_path) or not os.path.samefile(mount_path, mount):
                raise ValueError("mount point mismatch")
            reported_uuid = data.get("VolumeUUID")
            if not isinstance(reported_uuid, str) or str(uuid.UUID(reported_uuid)) != volume_uuid:
                raise ValueError("volume UUID mismatch")
        except (OSError, ValueError, ExpatError, subprocess.SubprocessError) as exc:
            if len(_diskutil_cache) >= 32:
                _diskutil_cache.pop(next(iter(_diskutil_cache)))
            _diskutil_cache[key] = (None, time.monotonic() + 2)
            raise MediaError("volume_identity", "无法验证外置卷身份", 503) from exc
        if len(_diskutil_cache) >= 32:
            _diskutil_cache.pop(next(iter(_diskutil_cache)))
        _diskutil_cache[key] = ("uuid:" + volume_uuid, 0)
        return "uuid:" + volume_uuid


def _open_mac_root(root: Path, mount: Path) -> tuple[int, str]:
    mount_fd = os.open(mount, _DIRECTORY_FLAGS)
    try:
        info = os.fstat(mount_fd)
        if (not os.path.ismount(mount) or info.st_dev == mount.parent.stat().st_dev
                or not os.path.samestat(info, mount.lstat())):
            raise MediaError("offline", "外置盘已断开", 503)
        identity = _verify_diskutil(mount, info.st_dev, _mac_volume_uuid(mount_fd))
        fd = os.dup(mount_fd)
        try:
            for part in root.relative_to(mount).parts:
                next_fd = os.open(part, _DIRECTORY_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = next_fd
                if os.fstat(fd).st_dev != info.st_dev:
                    raise MediaError("offline", "目录不在已验证卷中", 503)
            return fd, identity
        except BaseException:
            os.close(fd)
            raise
    finally:
        os.close(mount_fd)


def volume_id(root: Path) -> str:
    mount = _mac_mountpoint(root)
    if mount is not None:
        fd, identity = _open_mac_root(root, mount)
        os.close(fd)
        return identity
    return "dev:" + str(root.stat().st_dev)


class Volume:
    def __init__(self, root: Path, store, identity=volume_id):
        self.root = root.absolute()
        self.store = store
        self.identity = identity
        self.last_check = 0.0
        self.last_result = None

    def check(self, force=False, bind=False) -> dict:
        clock = time.monotonic()
        try:
            if (not force and not bind and self.last_result and clock - self.last_check < 2
                    and _mac_mountpoint(self.root) is None):
                return self.last_result
            if self.root.is_symlink() or not self.root.is_dir():
                raise MediaError("offline", "外置盘已断开", 503)
            identity = self.identity(self.root)
            saved = self.store.get("volume_id")
            saved_root = self.store.get("volume_root")
            if saved and (saved != identity or saved_root != str(self.root)):
                raise MediaError("volume_mismatch", "卷身份与索引不一致，已暂停访问", 503)
            if bind and not saved:
                with self.store.write() as con:
                    self.store.put(con, "volume_id", identity)
                    self.store.put(con, "volume_root", str(self.root))
            result = {"online": True, "reason": None, "identity": identity}
        except (OSError, MediaError) as exc:
            result = {"online": False, "reason": exc.message if isinstance(exc, MediaError) else "外置盘已断开"}
        self.last_result = result
        self.last_check = clock
        return result

    def require(self, bind=False):
        result = self.check(force=True, bind=bind)
        if not result["online"]:
            raise MediaError("offline", result["reason"], 503)
        return result

    def open_root(self):
        result = self.require()
        mount = _mac_mountpoint(self.root)
        if mount is not None:
            fd, identity = _open_mac_root(self.root, mount)
        else:
            fd = os.open(self.root, _DIRECTORY_FLAGS)
            identity = "dev:" + str(os.fstat(fd).st_dev)
        if identity != result["identity"]:
            os.close(fd)
            raise MediaError("volume_mismatch", "卷身份与索引不一致，已暂停访问", 503)
        return fd

    def open_file(self, relative: str, expected=None):
        result = self.require()
        parts = Path(relative).parts
        if not parts or Path(relative).is_absolute() or any(p in (".", "..") or p.startswith(".") for p in parts):
            raise MediaError("path", "媒体路径无效", 403)
        if not kind_of(Path(parts[-1])):
            raise MediaError("path", "媒体类型不受支持", 403)
        fd = None
        try:
            fd = self.open_root()
            device = os.fstat(fd).st_dev
            for part in parts[:-1]:
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = next_fd
                if os.fstat(fd).st_dev != device:
                    raise MediaError("path", "媒体不在已验证卷中", 403)
            file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                info = os.fstat(file_fd)
                if not stat.S_ISREG(info.st_mode) or info.st_dev != device or info.st_size <= 0:
                    raise MediaError("path", "媒体文件无效", 403)
                if expected and (info.st_size != expected["bytes"] or info.st_mtime_ns != expected["mtime_ns"]):
                    raise MediaError("changed", "文件已变化，请刷新索引", 409)
                return os.fdopen(file_fd, "rb")
            except BaseException:
                os.close(file_fd)
                raise
        except FileNotFoundError as exc:
            raise MediaError("missing", "媒体文件已不存在", 404) from exc
        except OSError as exc:
            raise MediaError("path", "无法安全读取媒体文件", 403) from exc
        finally:
            if fd is not None:
                os.close(fd)
