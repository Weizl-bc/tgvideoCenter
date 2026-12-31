import asyncio
import fcntl
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .config import PROJECT, Settings
from .jobs import Jobs
from .legacy import LegacyBridge
from .library import Library
from .mobile import PRIVATE_NETWORKS
from .previews import Previews
from .storage import Store
from .volume import MediaError, Volume
from .volume import volume_id


def _parse_client_ip(host: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not host:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _is_private_lan_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None) -> bool:
    return isinstance(ip, ipaddress.IPv4Address) and any(ip in network for network in PRIVATE_NETWORKS)


def _is_private_lan_host(host: str, allowed_ports: set[str]) -> bool:
    if host.count(":") != 1:
        return False
    addr, port = host.rsplit(":", 1)
    if port not in allowed_ports:
        return False
    try:
        ip = ipaddress.IPv4Address(addr)
    except ipaddress.AddressValueError:
        return False
    return any(ip in network for network in PRIVATE_NETWORKS)


def _lan_allowed(method: str, path: str) -> bool:
    if method == "POST":
        return bool(re.fullmatch(r"/api/v1/media/[a-f0-9]{32}/progress", path))
    if method not in ("GET", "HEAD"):
        return False
    if path in ("/", "/index.html") or re.fullmatch(
        r"/assets/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:js|css|woff2?|ttf|png|jpg|jpeg|webp|svg|ico)", path
    ):
        return ".." not in path
    return (
        path in ("/api/v1/session", "/api/v1/state", "/api/v1/library", "/api/v1/channel/messages", "/api/v1/events")
        or bool(re.fullmatch(r"/api/v1/media/[a-f0-9]{32}(?:/(?:cover|content))?", path))
        or bool(re.fullmatch(r"/api/v1/jobs/[a-f0-9]{32}", path))
    )


class RequestId(BaseModel):
    requestId: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


class DownloadRequest(RequestId):
    scope: Literal["selected", "allVideos"]
    snapshotId: str | None = Field(default=None, max_length=100)
    messageIds: list[str] = Field(default_factory=list, max_length=10000)
    includeUnverified: bool = False


class Progress(BaseModel):
    version: str = Field(max_length=64)
    positionMs: int = Field(ge=0, le=365 * 24 * 3600 * 1000)
    completed: bool = False


class Match(BaseModel):
    channelId: str = Field(max_length=100)
    messageId: str = Field(pattern=r"^\d{1,20}$")
    mediaId: str = Field(max_length=100)
    fileId: str = Field(pattern=r"^[a-f0-9]{32}$")


def parse_range(value, length):
    if not value or "," in value:
        return None
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", value.strip())
    if not match or not any(match.groups()):
        raise ValueError("range")
    start, end = match.groups()
    if not start:
        suffix = int(end)
        if suffix <= 0:
            raise ValueError("range")
        return max(0, length - suffix), length - 1
    start = int(start)
    end = min(int(end), length - 1) if end else length - 1
    if start >= length or end < start:
        raise ValueError("range")
    return start, end


def stream_file(handle, start, size):
    try:
        handle.seek(start)
        remaining = size
        while remaining:
            chunk = handle.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        handle.close()


def create_app(settings=None, bridge_factory=LegacyBridge, telegram_factory=None):
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app):
        volume_id(settings.runtime.parent)
        settings.runtime.mkdir(parents=True, exist_ok=True)
        lock = (settings.runtime / "server.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            raise RuntimeError("视频站实例已运行")
        store = Store(settings.database)
        volume = Volume(settings.media_root, store)
        library = Library(store, volume)
        bridge = bridge_factory(settings, store)
        options = {"telegram_factory": telegram_factory} if telegram_factory else {}
        jobs = Jobs(store, library, volume, bridge, **options)
        previews = Previews(library, settings.covers, settings.cache_limit)
        app.state.services = store, volume, library, bridge, jobs, previews
        app.state.token = secrets.token_urlsafe(32)
        app.state.lan_token = secrets.token_urlsafe(32)
        stopping = asyncio.Event()

        async def monitor():
            while not stopping.is_set():
                try:
                    await asyncio.to_thread(bridge.poll)
                    state = await asyncio.to_thread(volume.check, True)
                    if store.dirty and state["online"]:
                        await asyncio.to_thread(store.checkpoint)
                    active = jobs.active()
                    if (state["online"] and bridge.owned and active and active["status"] == "paused"
                            and active["error"] in ("外置盘已断开", "磁盘写入失败，请检查外置盘")):
                        await jobs.action(active["id"], "resume")
                except (MediaError, OSError):
                    pass
                try:
                    await asyncio.wait_for(stopping.wait(), timeout=3)
                except asyncio.TimeoutError:
                    pass

        monitor_task = asyncio.create_task(monitor())
        if settings.auto_scan and volume.check(force=True)["online"]:
            jobs.scan_submit("startup-" + secrets.token_hex(12))
        try:
            yield
        finally:
            stopping.set()
            await monitor_task
            await jobs.close()
            bridge.release()
            previews.close()
            store.close()
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()

    app = FastAPI(title="本地媒体站", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_only(request, call_next):
        client_ip = _parse_client_ip(request.client.host if request.client else None)
        is_loopback = client_ip is not None and client_ip.is_loopback
        is_lan = not is_loopback and _is_private_lan_ip(client_ip)
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        loopback_hosts = {"127.0.0.1:8765"}
        allowed_ports = {"8765"}
        if os.environ.get("TGVIDEO_DEV") == "1":
            loopback_hosts.add("127.0.0.1:5173")
            allowed_ports.add("5173")
        if is_loopback:
            if host not in loopback_hosts or (origin and origin not in {"http://" + h for h in loopback_hosts}):
                return JSONResponse({"code": "origin", "message": "仅允许本机访问"}, status_code=403)
        elif is_lan:
            if not _is_private_lan_host(host, allowed_ports) or (origin and origin != "http://" + host):
                return JSONResponse({"code": "origin", "message": "仅允许本机或同一局域网访问"}, status_code=403)
            if not _lan_allowed(request.method, request.url.path):
                return JSONResponse({"code": "local_only", "message": "该操作仅允许在 Mac 本机执行"}, status_code=403)
        else:
            return JSONResponse({"code": "origin", "message": "仅允许本机或同一局域网访问"}, status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"code": "origin", "message": "拒绝跨站访问"}, status_code=403)
        request.state.lan = is_lan
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            token = request.headers.get("x-local-token", "")
            expected_token = app.state.lan_token if is_lan else app.state.token
            if not origin or (is_lan and origin != "http://" + host) or not secrets.compare_digest(token, expected_token):
                return JSONResponse({"code": "token", "message": "本机操作令牌无效，请刷新页面"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(MediaError)
    async def media_error(request, exc):
        return JSONResponse({"code": exc.code, "message": exc.message}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse({"code": "validation", "message": "请求参数无效"}, status_code=400)

    def services():
        return app.state.services

    def state_data(is_lan: bool = False):
        store, volume, library, bridge, jobs, previews = services()
        status = volume.check()
        latest = jobs.latest()
        active = jobs.active()
        scan = store.one("SELECT id FROM jobs WHERE type='scan' AND status IN ('queued','running') ORDER BY created_at DESC LIMIT 1")
        if latest:
            latest.pop("items", None)
        if active:
            active.pop("items", None)
        legacy = dict(bridge.state())
        if is_lan:
            legacy["url"] = None
        return {"volume": {"online": status["online"], "reason": status["reason"]},
                "lastScan": store.get("last_scan"), "storageWarning": store.storage_error,
                "mediaRevision": store.get("media_revision"), "scanning": bool(scan),
                "channel": jobs.channel(), "legacy": legacy, "activeJob": active, "latestJob": latest}

    @app.get("/api/v1/session")
    def session(request: Request):
        return {"token": app.state.lan_token if getattr(request.state, "lan", False) else app.state.token}

    @app.get("/api/v1/state")
    def state(request: Request):
        return state_data(getattr(request.state, "lan", False))

    @app.get("/api/v1/library")
    def library_list(kind: Literal["video", "photo"] = "video", q: str = "", sort: Literal["newest", "size"] = "newest",
                     page: int = 1, pageSize: int = 24, continueWatching: bool = False):
        if page < 1 or pageSize not in (24, 48, 96) or len(q) > 300:
            raise MediaError("pagination", "分页或搜索参数无效")
        return services()[2].listing(kind, q, sort, page, pageSize, continueWatching)

    @app.get("/api/v1/media/{fid}")
    def media_detail(fid: str, q: str = "", sort: Literal["newest", "size"] = "newest",
                     continueWatching: bool = False):
        lib = services()[2]
        detail = lib.detail(fid)
        rows = lib.listing(detail["kind"], q[:300], sort, 1, 1000000, continueWatching)["items"]
        ids = [r["id"] for r in rows]
        index = ids.index(fid) if fid in ids else -1
        previous_item = rows[index - 1] if index > 0 else None
        next_item = rows[index + 1] if index >= 0 and index + 1 < len(rows) else None
        detail["previousId"] = previous_item["id"] if previous_item else None
        detail["nextId"] = next_item["id"] if next_item else None
        detail["previousVersion"] = previous_item["version"] if previous_item else None
        detail["nextVersion"] = next_item["version"] if next_item else None
        return detail

    @app.get("/api/v1/media/{fid}/cover")
    def cover(fid: str):
        data = services()[5].request(fid)
        if not data:
            return Response(status_code=202, headers={"Retry-After": "2"})
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @app.api_route("/api/v1/media/{fid}/content", methods=["GET", "HEAD"])
    def content(fid: str, request: Request):
        row, handle = services()[2].open(fid)
        length = row["bytes"]
        etag = '"' + row["version"] + '"'
        headers = {"Accept-Ranges": "bytes", "ETag": etag, "Content-Length": str(length),
                   "Cache-Control": "private, no-cache"}
        if request.headers.get("if-none-match") == etag and not request.headers.get("range"):
            handle.close()
            headers.pop("Content-Length", None)
            return Response(status_code=304, headers=headers)
        mime = mimetypes.guess_type(row["relative_path"])[0] or "application/octet-stream"
        value = request.headers.get("range")
        if request.headers.get("if-range") and request.headers["if-range"] != etag:
            value = None
        try:
            selected = parse_range(value, length)
        except ValueError:
            handle.close()
            return Response(status_code=416, headers={"Content-Range": "bytes */" + str(length)})
        start, end = selected if selected else (0, length - 1)
        size = end - start + 1
        if selected:
            headers["Content-Range"] = f"bytes {start}-{end}/{length}"
            headers["Content-Length"] = str(size)
        status = 206 if selected else 200
        if request.method == "HEAD":
            handle.close()
            return Response(status_code=status, headers=headers, media_type=mime)
        return StreamingResponse(stream_file(handle, start, size), status_code=status, headers=headers, media_type=mime)

    @app.post("/api/v1/media/{fid}/progress")
    def progress(fid: str, body: Progress):
        services()[2].progress(fid, body.version, body.positionMs, body.completed)
        return {"ok": True}

    @app.post("/api/v1/media/{fid}/{action}")
    def local_action(fid: str, action: Literal["open", "reveal"]):
        lib = services()[2]
        row, handle = lib.open(fid)
        handle.close()
        path = settings.media_root / row["relative_path"]
        if sys.platform != "darwin":
            raise MediaError("platform", "本机定位仅支持 macOS", 503)
        try:
            subprocess.run(["open", *(["-R"] if action == "reveal" else []), str(path)],
                           capture_output=True, timeout=10, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise MediaError("open", "本机应用无法打开文件", 503) from exc
        return {"ok": True}

    @app.get("/api/v1/channel/messages")
    def messages(kind: Literal["all", "video", "photo"] = "all",
                 status: Literal["all", "downloaded", "missing", "downloading", "queued", "failed", "review"] = "all",
                 q: str = "", page: int = 1, pageSize: int = 50, snapshotId: str | None = None):
        if page < 1 or pageSize not in (50, 100, 200) or len(q) > 300:
            raise MediaError("pagination", "分页或搜索参数无效")
        store, _, _, _, jobs, _ = services()
        if snapshotId and snapshotId != store.get("active_snapshot"):
            raise MediaError("snapshot", "频道快照已变化，请刷新", 409)
        return jobs.listing(kind, status, q, page, pageSize)

    @app.get("/api/v1/channel/preview")
    def channel_preview():
        store, _, _, _, jobs, _ = services()
        rows = [r for r in jobs.rows() if r["kind"] == "video" and r["status"] in ("missing", "failed", "review")]
        review_rows = [r for r in rows if r["status"] == "review"]
        return {"snapshotId": store.get("active_snapshot"), "total": len(rows),
                "review": len(review_rows),
                "reviewKnownBytes": sum(r["bytes"] or 0 for r in review_rows),
                "reviewUnknown": sum(not r["bytes"] for r in review_rows),
                "knownBytes": sum(r["bytes"] or 0 for r in rows),
                "unknown": sum(not r["bytes"] for r in rows)}

    @app.post("/api/v1/channel/match")
    def match(body: Match):
        store, volume, lib, bridge, jobs, _ = services()
        snapshot = store.get("active_snapshot")
        message = store.one("SELECT * FROM messages WHERE snapshot_id=? AND id=? AND channel_id=? AND media_id=?",
                            (snapshot, body.messageId, body.channelId, body.mediaId))
        candidate = store.one("""SELECT * FROM links WHERE channel_id=? AND message_id=? AND media_id=?
            AND file_id=? AND confidence='candidate'""", (body.channelId, body.messageId, body.mediaId, body.fileId))
        if not message or not candidate:
            raise MediaError("match", "候选关系已变化，请刷新", 409)
        row, handle = lib.open(body.fileId)
        handle.close()
        if row["kind"] != message["kind"]:
            raise MediaError("match", "媒体类型不一致", 409)
        with store.write() as con:
            con.execute("""UPDATE links SET confidence='verified',source='manual',reason='用户确认'
                WHERE channel_id=? AND message_id=? AND media_id=? AND file_id=?""",
                        (body.channelId, body.messageId, body.mediaId, body.fileId))
        return {"ok": True}

    @app.post("/api/v1/control/takeover")
    async def takeover():
        await asyncio.to_thread(services()[3].acquire)
        try:
            await asyncio.to_thread(services()[3].import_database)
            await asyncio.to_thread(services()[2].reconcile)
        except MediaError as exc:
            # 接管权已取得，用户仍可通过只读导入入口重试。
            return {"ok": True, "imported": False, "reason": exc.message}
        return {"ok": True}

    @app.post("/api/v1/control/import-legacy")
    async def import_legacy():
        result = await asyncio.to_thread(services()[3].import_database)
        await asyncio.to_thread(services()[2].reconcile)
        return result

    @app.post("/api/v1/control/release")
    def release():
        _, _, _, bridge, jobs, _ = services()
        if jobs.task and not jobs.task.done():
            raise MediaError("busy", "请先暂停当前频道任务", 409)
        bridge.release()
        return {"ok": True}

    @app.post("/api/v1/jobs/scan", status_code=202)
    async def scan(body: RequestId):
        return services()[4].scan_submit(body.requestId)

    @app.post("/api/v1/jobs/sync", status_code=202)
    async def sync(body: RequestId):
        return services()[4].submit(body.requestId, "sync")

    @app.post("/api/v1/jobs/download", status_code=202)
    async def download(body: DownloadRequest):
        return services()[4].submit(body.requestId, body.scope, body.snapshotId, body.messageIds, body.includeUnverified)

    @app.get("/api/v1/jobs/{job_id}")
    def job(job_id: str):
        return services()[4].detail(job_id)

    @app.post("/api/v1/jobs/{job_id}/{action}")
    async def job_action(job_id: str, action: Literal["pause", "resume", "retry"], body: RequestId):
        return await services()[4].action(job_id, action)

    @app.get("/api/v1/events")
    async def events(request: Request):
        is_lan = bool(getattr(request.state, "lan", False))

        async def generate():
            previous = None
            seq = 0
            while not await request.is_disconnected():
                payload = json.dumps(await asyncio.to_thread(state_data, is_lan), ensure_ascii=False, sort_keys=True)
                if payload != previous:
                    seq += 1
                    yield f"id: {seq}\nevent: state\ndata: {payload}\n\n"
                    previous = payload
                else:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(1)
        return StreamingResponse(generate(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    dist = PROJECT / "code/front/dist"
    if dist.is_dir():
        # 将构建资源载入内存，外置盘断开时已启动的站点仍可刷新页面。
        assets = {p.relative_to(dist).as_posix(): p.read_bytes() for p in dist.rglob("*")
                  if p.is_file() and not p.is_symlink()}

        @app.get("/{asset_path:path}", name="frontend")
        def frontend(asset_path: str):
            name = asset_path or "index.html"
            if name not in assets:
                return Response(status_code=404)
            headers = {"Cache-Control": "no-store" if name == "index.html" else "public, max-age=31536000, immutable"}
            if name == "index.html":
                headers["Content-Security-Policy"] = (
                    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                    "img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self'; "
                    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
                )
            return Response(assets[name], media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
                            headers=headers)
    else:
        @app.get("/", response_class=HTMLResponse)
        def missing_frontend():
            return "<html lang='zh-CN'><meta charset='utf-8'><p>请先运行 scripts/启动视频站.command 构建前端。</p></html>"
    return app


app = create_app()
