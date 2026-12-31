import ctypes
import os
import plistlib
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from localmedia import volume


UUID_A = "11111111-2222-3333-4444-555555555555"
UUID_B = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


class MemoryStore:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    @contextmanager
    def write(self):
        yield self

    def put(self, connection, key, value):
        self.data[key] = value


class StatWithDevice:
    def __init__(self, original, device):
        self.original = original
        self.st_dev = device

    def __getattr__(self, name):
        return getattr(self.original, name)


@pytest.fixture
def mac_mount(tmp_path, monkeypatch):
    volumes = tmp_path / "Volumes"
    mount = volumes / "TestDisk"
    root = mount / "tg_data" / "nested"
    root.mkdir(parents=True)
    (root / "clip.mp4").write_bytes(b"synthetic test content")
    state = SimpleNamespace(
        mount=mount, root=root, mounted=True, uuid=UUID_A, calls=[],
        response=None, error=None, child_devices={},
        parent_device=volumes.stat().st_dev + 1,
    )
    real_stat = Path.stat
    real_fstat = os.fstat
    real_ismount = os.path.ismount

    def simulated_stat(path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        if path == volumes:
            return StatWithDevice(info, state.parent_device)
        return info

    def simulated_fstat(fd):
        info = real_fstat(fd)
        device = state.child_devices.get((info.st_dev, info.st_ino))
        return StatWithDevice(info, device) if device is not None else info

    def simulated_ismount(path):
        return state.mounted if Path(path) == mount else real_ismount(path)

    def diskutil(command, **kwargs):
        state.calls.append((command, kwargs))
        if state.error:
            raise state.error
        data = state.response if state.response is not None else {
            "Mounted": state.mounted, "MountPoint": str(mount), "VolumeUUID": state.uuid,
        }
        return SimpleNamespace(stdout=data if isinstance(data, bytes) else plistlib.dumps(data))

    monkeypatch.setattr(volume, "_VOLUMES_DIR", volumes)
    monkeypatch.setattr(volume, "sys", SimpleNamespace(platform="darwin", byteorder=sys.byteorder))
    monkeypatch.setattr(volume, "_diskutil_cache", {})
    monkeypatch.setattr(volume, "_mac_volume_uuid", lambda fd: state.uuid)
    monkeypatch.setattr(volume, "subprocess", SimpleNamespace(run=diskutil, SubprocessError=subprocess.SubprocessError))
    monkeypatch.setattr(Path, "stat", simulated_stat)
    monkeypatch.setattr(os, "fstat", simulated_fstat)
    monkeypatch.setattr(os.path, "ismount", simulated_ismount)
    return state


def test_nested_directory_uses_mountpoint_and_reuses_diskutil(mac_mount):
    store = MemoryStore()
    media = volume.Volume(mac_mount.root, store)
    assert media.require(bind=True)["identity"] == "uuid:" + UUID_A
    for _ in range(5):
        assert media.require()["identity"] == "uuid:" + UUID_A
    with media.open_file("clip.mp4") as handle:
        assert handle.read() == b"synthetic test content"
    assert len(mac_mount.calls) == 1
    command, options = mac_mount.calls[0]
    assert command == ["/usr/sbin/diskutil", "info", "-plist", str(mac_mount.mount)]
    assert options == {"capture_output": True, "timeout": 5, "check": True}
    assert store.data == {"volume_id": "uuid:" + UUID_A, "volume_root": str(mac_mount.root)}


def test_mount_root_and_concurrent_checks_share_diskutil_result(mac_mount):
    with ThreadPoolExecutor(max_workers=8) as executor:
        identities = list(executor.map(volume.volume_id, [mac_mount.mount, mac_mount.root] * 8))
    assert identities == ["uuid:" + UUID_A] * 16
    assert len(mac_mount.calls) == 1


def test_unmounted_directory_is_rejected_immediately(mac_mount):
    store = MemoryStore()
    media = volume.Volume(mac_mount.root, store)
    assert media.check(bind=True)["online"]
    mac_mount.mounted = False
    assert not media.check()["online"]
    with pytest.raises(volume.MediaError):
        media.require(bind=True)
    with pytest.raises(volume.MediaError):
        media.open_file("clip.mp4")
    assert store.data["volume_id"] == "uuid:" + UUID_A
    assert len(mac_mount.calls) == 1


def test_mount_must_have_a_different_device_from_parent(mac_mount):
    mac_mount.parent_device = mac_mount.mount.stat().st_dev
    with pytest.raises(volume.MediaError, match="外置盘已断开"):
        volume.volume_id(mac_mount.root)
    assert not mac_mount.calls


def test_nested_mount_and_file_on_another_device_are_rejected(mac_mount):
    info = mac_mount.root.stat()
    key = (info.st_dev, info.st_ino)
    mac_mount.child_devices[key] = info.st_dev + 2
    with pytest.raises(volume.MediaError, match="目录不在已验证卷中"):
        volume.volume_id(mac_mount.root)
    mac_mount.child_devices.clear()
    file_info = (mac_mount.root / "clip.mp4").stat()
    mac_mount.child_devices[(file_info.st_dev, file_info.st_ino)] = file_info.st_dev + 2
    media = volume.Volume(mac_mount.root, MemoryStore())
    with pytest.raises(volume.MediaError, match="媒体文件无效"):
        media.open_file("clip.mp4")


def test_replaced_disk_with_reused_device_is_rejected(mac_mount):
    store = MemoryStore()
    media = volume.Volume(mac_mount.root, store)
    media.require(bind=True)
    mac_mount.uuid = UUID_B
    assert not media.check()["online"]
    with pytest.raises(volume.MediaError):
        media.require(bind=True)
    with pytest.raises(volume.MediaError):
        media.open_file("clip.mp4")
    assert store.data["volume_id"] == "uuid:" + UUID_A
    assert len(mac_mount.calls) == 2


def test_disk_replaced_between_check_and_open_is_rejected(mac_mount, monkeypatch):
    media = volume.Volume(mac_mount.root, MemoryStore())
    media.require(bind=True)
    identities = iter([UUID_A, UUID_B])

    def changing_uuid(fd):
        mac_mount.uuid = next(identities)
        return mac_mount.uuid

    monkeypatch.setattr(volume, "_mac_volume_uuid", changing_uuid)
    with pytest.raises(volume.MediaError, match="卷身份与索引不一致"):
        media.open_file("clip.mp4")


@pytest.mark.parametrize("response", [
    {"Mounted": False, "MountPoint": "/", "VolumeUUID": UUID_A},
    {"Mounted": True, "MountPoint": "/", "VolumeUUID": UUID_A},
    {"Mounted": True, "MountPoint": "/", "VolumeUUID": UUID_B},
    {"Mounted": True, "MountPoint": "/", "VolumeUUID": ""},
    b"not a plist",
])
def test_invalid_diskutil_response_fails_closed_and_is_throttled(mac_mount, response):
    mac_mount.response = response
    for _ in range(3):
        with pytest.raises(volume.MediaError, match="无法验证外置卷身份"):
            volume.volume_id(mac_mount.root)
    assert len(mac_mount.calls) == 1


@pytest.mark.parametrize("reported_uuid", [UUID_B, "invalid"])
def test_diskutil_uuid_must_match_pinned_mount(mac_mount, reported_uuid):
    mac_mount.response = {
        "Mounted": True, "MountPoint": str(mac_mount.mount), "VolumeUUID": reported_uuid,
    }
    with pytest.raises(volume.MediaError, match="无法验证外置卷身份"):
        volume.volume_id(mac_mount.root)


def test_unavailable_native_uuid_never_uses_cached_diskutil(mac_mount, monkeypatch):
    assert volume.volume_id(mac_mount.root) == "uuid:" + UUID_A

    def unavailable(fd):
        raise volume.MediaError("volume_identity", "无法验证外置卷身份", 503)

    monkeypatch.setattr(volume, "_mac_volume_uuid", unavailable)
    with pytest.raises(volume.MediaError, match="无法验证外置卷身份"):
        volume.volume_id(mac_mount.root)
    assert len(mac_mount.calls) == 1


def test_diskutil_failure_can_retry_after_backoff(mac_mount, monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(volume, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    mac_mount.error = subprocess.TimeoutExpired("diskutil", 5)
    with pytest.raises(volume.MediaError):
        volume.volume_id(mac_mount.root)
    mac_mount.error = None
    with pytest.raises(volume.MediaError):
        volume.volume_id(mac_mount.root)
    clock[0] += 2.1
    assert volume.volume_id(mac_mount.root) == "uuid:" + UUID_A
    assert len(mac_mount.calls) == 2


def test_symlink_in_root_is_rejected(mac_mount):
    alias = mac_mount.mount / "alias"
    alias.symlink_to(mac_mount.root.parent, target_is_directory=True)
    media = volume.Volume(alias / "nested", MemoryStore())
    assert not media.check(force=True)["online"]
    with pytest.raises(volume.MediaError):
        media.open_file("clip.mp4")


def test_local_temporary_directory_still_uses_device_id(mac_mount, tmp_path):
    local = tmp_path / "local"
    local.mkdir()
    (local / "clip.mp4").write_bytes(b"local test")
    media = volume.Volume(local, MemoryStore())
    assert media.require(bind=True)["identity"] == "dev:" + str(local.stat().st_dev)
    with media.open_file("clip.mp4") as handle:
        assert handle.read() == b"local test"
    assert not mac_mount.calls


def test_native_uuid_buffer_format(monkeypatch):
    def fake_getattrlist(fd, attributes, buffer, length, options):
        attrs = ctypes.cast(attributes, ctypes.POINTER(volume._AttrList)).contents
        assert fd == 42 and length == 20 and options == 0
        assert attrs.bitmapcount == 5 and attrs.volattr == 0x80040000
        data = (20).to_bytes(4, sys.byteorder) + uuid.UUID(UUID_A).bytes
        ctypes.memmove(buffer, data, length)
        return 0

    monkeypatch.setattr(volume, "_get_fgetattrlist", lambda: fake_getattrlist)
    assert volume._mac_volume_uuid(42) == UUID_A


@pytest.mark.parametrize("data", [
    (20).to_bytes(4, sys.byteorder) + bytes(16),
    (4).to_bytes(4, sys.byteorder) + uuid.UUID(UUID_A).bytes,
])
def test_native_uuid_missing_or_invalid_fails_closed(monkeypatch, data):
    def fake_getattrlist(fd, attributes, buffer, length, options):
        ctypes.memmove(buffer, data, length)
        return 0

    monkeypatch.setattr(volume, "_get_fgetattrlist", lambda: fake_getattrlist)
    with pytest.raises(volume.MediaError, match="无法验证外置卷身份"):
        volume._mac_volume_uuid(42)
