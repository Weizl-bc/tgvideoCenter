"""隔离演示的无网络验收测试。所有文件均由本测试在临时目录生成。"""

import asyncio
import hashlib
import os
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from demo_server import (
    TEMP_PARENT,
    SyntheticBridge,
    SyntheticTelegram,
    build_frontend,
    clean_env,
    create_demo_app,
    generate_samples,
)


@pytest.fixture(scope="module")
def demo():
    with tempfile.TemporaryDirectory(prefix="tgvideo-demo-test-", dir=TEMP_PARENT) as temporary:
        root = Path(temporary)
        samples = generate_samples(root, seconds=2)
        frontend = root / "frontend"
        frontend.mkdir()
        (frontend / "index.html").write_text("<html><body><div id='app'></div></body></html>", encoding="utf-8")
        app = create_demo_app(root, samples, frontend)
        with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
            token = client.get("/api/v1/session").json()["token"]
            headers = {"Origin": "http://127.0.0.1:8765", "X-Local-Token": token}
            yield root, samples, client, headers


def wait_job(client, job_id):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        response = client.get("/api/v1/jobs/" + job_id)
        assert response.status_code == 200
        job = response.json()
        if job["status"] in ("finished", "failed", "paused"):
            return job
        time.sleep(.05)
    pytest.fail("模拟任务超时")


def cover_bytes(client, url):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        response = client.get(url)
        if response.status_code != 202:
            assert response.status_code == 200, response.text
            return response.content
        time.sleep(.05)
    pytest.fail("模拟封面生成超时")


def test_synthetic_media_and_covers(demo):
    root, samples, client, _ = demo
    assert "隔离演示" in client.get("/").text
    assert "隔离演示" in client.get("/index.html").text
    for kind, count in (("video", 4), ("photo", 8)):
        listing = client.get("/api/v1/library", params={"kind": kind}).json()
        assert listing["total"] == count
        assert all("模拟" in item["title"] for item in listing["items"])
        item = listing["items"][0]
        import io
        with Image.open(io.BytesIO(cover_bytes(client, item["cover"]))) as cover:
            assert cover.format == "JPEG"
            assert min(cover.size) > 100
        content = f"/api/v1/media/{item['id']}/content"
        head = client.head(content)
        assert head.status_code == 200
        assert int(head.headers["content-length"]) == item["bytes"]
        partial = client.get(content, headers={"Range": "bytes=0-31"})
        assert partial.status_code == 206
        assert len(partial.content) == 32
        assert client.get(content, headers={"Range": "bytes=999999999-"}).status_code == 416

    orientations = {"photo": set(), "video": set()}
    for sample in samples.values():
        assert sample.path.resolve().is_relative_to(root / "synthetic_sources")
        if sample.info["kind"] == "photo":
            with Image.open(sample.path) as image:
                orientations["photo"].add(image.width > image.height)
                image.verify()
        else:
            result = subprocess.run(
                ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height", "-of", "csv=p=0", str(sample.path)],
                check=True, capture_output=True, text=True, env=clean_env(root),
            )
            width, height = map(int, result.stdout.strip().split(","))
            assert {width, height} == {720, 1280}
            orientations["video"].add(width > height)
    assert orientations == {"photo": {True, False}, "video": {True, False}}


def test_original_frontend_build_and_assets(demo):
    root, samples, _, _ = demo
    build_root = root / "build-check"
    build_root.mkdir()
    frontend = build_frontend(build_root)
    app = create_demo_app(root, samples, frontend)
    # 静态响应不需要启动第二个共享运行目录的应用生命周期。
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))
    try:
        index = client.get("/")
        assert index.status_code == 200 and "隔离演示" in index.text
        asset = re.search(r'src="([^"]+\.js)"', index.text)
        assert asset and client.get(asset.group(1)).status_code == 200
    finally:
        client.close()


def test_simulated_sync_and_download(demo):
    root, samples, client, headers = demo
    state = client.get("/api/v1/state").json()
    assert state["channel"]["title"] == "【模拟】隔离验收频道"
    assert state["legacy"]["owned"] and not state["legacy"]["running"]
    initial = client.get("/api/v1/channel/messages").json()
    assert len(initial["items"]) == 6
    assert sum(row["status"] == "downloaded" for row in initial["items"]) == 2
    sync = client.post("/api/v1/jobs/sync", headers=headers, json={"requestId": "test-synthetic-sync"})
    assert sync.status_code == 202
    assert wait_job(client, sync.json()["id"])["status"] == "finished"
    snapshot = client.get("/api/v1/channel/messages").json()
    assert snapshot["snapshotId"] != initial["snapshotId"]
    ids = [row["id"] for row in snapshot["items"] if row["status"] == "missing"]
    assert {samples[mid].info["kind"] for mid in ids} == {"photo", "video"}
    request = {"requestId": "test-synthetic-download", "scope": "selected",
               "snapshotId": snapshot["snapshotId"], "messageIds": ids}
    download = client.post("/api/v1/jobs/download", headers=headers, json=request)
    assert download.status_code == 202
    job = wait_job(client, download.json()["id"])
    assert job["status"] == "finished" and job["completed"] == len(ids) and job["failed"] == 0
    repeated = client.post("/api/v1/jobs/download", headers=headers, json=request)
    assert repeated.json()["id"] == job["id"]
    messages = client.get("/api/v1/channel/messages").json()["items"]
    assert all(row["status"] == "downloaded" for row in messages)
    for row in messages:
        sample = samples[row["id"]]
        data = client.get(f"/api/v1/media/{row['fileId']}/content")
        assert data.status_code == 200
        assert hashlib.sha256(data.content).digest() == hashlib.sha256(sample.path.read_bytes()).digest()
        destination = root / "synthetic_media" / "dashboard_downloads" / row["id"]
        assert (destination / ("media" + sample.path.suffix)).is_file()


def test_no_real_fallback_or_local_actions(demo):
    root, samples, client, headers = demo
    library = client.get("/api/v1/library", params={"kind": "photo"}).json()["items"]
    item = library[0]
    services = client.app.state.services
    store, volume, _, bridge, _, previews = services
    assert isinstance(bridge, SyntheticBridge)
    assert volume.root == root / "synthetic_media"
    assert store.path == root / "runtime" / "library.sqlite3"
    assert previews.directory.is_relative_to(root)
    for action in ("open", "reveal"):
        response = client.post(f"/api/v1/media/{item['id']}/{action}", headers=headers)
        assert response.status_code == 403
    row = store.one("SELECT relative_path FROM files WHERE id=?", (item["id"],))
    path = volume.root / row["relative_path"]
    held = path.with_suffix(".held")
    path.rename(held)
    try:
        path.symlink_to(samples["1101"].path)
        assert client.get(f"/api/v1/media/{item['id']}/content").status_code == 403
        path.unlink()
        assert client.get(f"/api/v1/media/{item['id']}/content").status_code == 404
    finally:
        if path.is_symlink():
            path.unlink()
        held.rename(path)
    assert client.get(f"/api/v1/media/{item['id']}/content").status_code == 200
    offline = volume.root.with_name("synthetic_media_offline")
    volume.root.rename(offline)
    try:
        assert client.get(f"/api/v1/media/{item['id']}/content").status_code == 503
    finally:
        offline.rename(volume.root)
    assert client.get("/api/v1/library", headers={"Host": "example.invalid"}).status_code == 403
    assert client.post("/api/v1/jobs/sync", json={"requestId": "no-token-here"}).status_code == 403


def test_missing_synthetic_source_fails_closed(demo, monkeypatch):
    root, samples, _, _ = demo
    sample = samples["1102"]
    held = sample.path.with_suffix(".held")
    sample.path.rename(held)
    try:
        def no_network(*args, **kwargs):
            raise AssertionError("隔离演示不得联网")

        monkeypatch.setattr(socket.socket, "connect", no_network)
        transport = SyntheticTelegram(SyntheticBridge(None, None), samples, root / "synthetic_sources")
        fetched, _ = asyncio.run(transport.fetch("1102"))
        with tempfile.TemporaryFile(dir=root) as output:
            with pytest.raises(FileNotFoundError):
                asyncio.run(transport.transfer(fetched, output, lambda *_: None))
            assert os.fstat(output.fileno()).st_size == 0
            sample.path.symlink_to(samples["1101"].path)
            try:
                with pytest.raises(OSError):
                    asyncio.run(transport.transfer(fetched, output, lambda *_: None))
                assert os.fstat(output.fileno()).st_size == 0
            finally:
                sample.path.unlink()
        assert asyncio.run(transport.fetch("999999")) == (None, None)
    finally:
        held.rename(sample.path)
