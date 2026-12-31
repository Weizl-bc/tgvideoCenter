"""手动开启的可信局域网播放代理。导入本模块不会监听端口。"""

import http.client
import ipaddress
import json
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

UPSTREAM_HOST = "127.0.0.1"
UPSTREAM_PORT = 8765
MOBILE_PORT = 8766
PAIR_SECONDS = 300
SESSION_SECONDS = 4 * 60 * 60
COOKIE_NAME = "localmedia_mobile"
PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
DIST_INDEX = Path(__file__).resolve().parents[2] / "front" / "dist" / "index.html"
MEDIA_ID = r"[a-f0-9]{32}"
MAX_STATE = 1024 * 1024
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self'; "
        "font-src 'self' data:; object-src 'none'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'self'"
    ),
}


def private_address(value):
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        return False
    return any(address in network for network in PRIVATE_NETWORKS)


@dataclass(frozen=True)
class Interface:
    name: str
    address: ipaddress.IPv4Address
    network: ipaddress.IPv4Network

    def __post_init__(self):
        if (not re.fullmatch(r"en\d+", self.name) or not private_address(self.address)
                or not any(self.network.subnet_of(n) for n in PRIVATE_NETWORKS)
                or self.address not in self.network or self.network.prefixlen > 30
                or self.address in (self.network.network_address, self.network.broadcast_address)):
            raise ValueError("invalid private interface")

    def allows(self, value):
        try:
            address = ipaddress.IPv4Address(value)
        except ipaddress.AddressValueError:
            return False
        return (private_address(address) and address in self.network
                and address not in (self.network.network_address, self.network.broadcast_address))


def parse_interfaces(output):
    """只接受已启用的 macOS en 网卡及其真实 IPv4 子网掩码。"""
    result = []
    name = None
    for line in output.splitlines():
        heading = re.match(r"^(\S+): flags=\d+<([^>]*)>", line)
        if heading:
            flags = set(heading.group(2).split(","))
            name = heading.group(1) if {"UP", "RUNNING"} <= flags else None
            continue
        match = re.match(r"\s+inet\s+(\d+\.\d+\.\d+\.\d+)\s+netmask\s+(0x[0-9a-fA-F]+|[\d.]+)", line)
        if not name or not match:
            continue
        try:
            address = ipaddress.IPv4Address(match.group(1))
            mask = match.group(2)
            number = int(mask, 16) if mask.startswith("0x") else int(ipaddress.IPv4Address(mask))
            if not 0 <= number <= 0xffffffff:
                continue
            bits = f"{number:032b}"
            if not re.fullmatch(r"1+0+", bits):
                continue
            network = ipaddress.IPv4Network((address, bits.count("1")), strict=False)
            interface = Interface(name, address, network)
        except (ValueError, ipaddress.AddressValueError):
            continue
        if interface not in result:
            result.append(interface)
    return result


class Pairing:
    """一次配对，固定有效期，失败计数全局共享。"""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.code = f"{secrets.randbelow(100_000_000):08d}"
        self.pair_until = clock() + PAIR_SECONDS
        self.failures = deque()
        self.total_failures = 0
        self.cookie = None
        self.csrf = None
        self.peer = None
        self.session_until = 0

    def pair(self, code, peer):
        with self.lock:
            now = self.clock()
            if self.code is None or now >= self.pair_until or self.total_failures >= 20:
                return 403, None
            while self.failures and now - self.failures[0] >= 60:
                self.failures.popleft()
            if len(self.failures) >= 5:
                return 429, None
            if not re.fullmatch(r"[0-9]{8}", code) or not secrets.compare_digest(code, self.code):
                self.failures.append(now)
                self.total_failures += 1
                return 403, None
            self.code = None
            self.cookie = secrets.token_urlsafe(32)
            self.csrf = secrets.token_urlsafe(32)
            self.peer = peer
            self.session_until = now + SESSION_SECONDS
            return 303, self.cookie

    def authorized(self, cookie, peer):
        with self.lock:
            return (self.cookie is not None and peer == self.peer and self.clock() < self.session_until
                    and bool(re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie or ""))
                    and secrets.compare_digest(cookie, self.cookie))

    def valid_csrf(self, value):
        with self.lock:
            return (self.csrf is not None and bool(re.fullmatch(r"[A-Za-z0-9_-]{43}", value or ""))
                    and secrets.compare_digest(value, self.csrf))

    def session_token(self):
        with self.lock:
            return self.csrf

    def active(self):
        with self.lock:
            now = self.clock()
            return ((self.code is not None and now < self.pair_until and self.total_failures < 20)
                    or (self.cookie is not None and now < self.session_until))

    def revoke(self):
        with self.lock:
            self.code = self.cookie = self.csrf = self.peer = None
            self.session_until = 0


class Rejected(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


def route_target(target):
    """返回唯一允许的上游路径和类别，拒绝路径编码、重复参数及未知参数。"""
    if (len(target) > 2048 or not target.startswith("/") or target.startswith("//")
            or any(c in target for c in ("\\", "#"))
            or any(ord(c) < 33 or ord(c) == 127 for c in target)):
        raise Rejected(400, "请求地址无效")
    parts = urlsplit(target)
    path = parts.path
    if parts.scheme or parts.netloc or "%" in path or re.search(r"%(?![0-9a-fA-F]{2})", parts.query):
        raise Rejected(400, "请求地址无效")

    if path in ("/", "/index.html") or re.fullmatch(
            r"/assets/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:js|css|woff2?|ttf|png|jpg|jpeg|webp|svg|ico)", path):
        if ".." in path:
            raise Rejected(404, "接口不可用")
        category, allowed = "static", set()
    elif path == "/api/v1/library":
        category, allowed = "library", {"kind", "q", "sort", "page", "pageSize", "continueWatching"}
    elif path == "/api/v1/channel/messages":
        category, allowed = "messages", {"kind", "status", "q", "page", "pageSize", "snapshotId"}
    elif re.fullmatch(rf"/api/v1/media/{MEDIA_ID}", path):
        category, allowed = "detail", {"q", "sort", "continueWatching"}
    elif re.fullmatch(rf"/api/v1/media/{MEDIA_ID}/cover", path):
        category, allowed = "cover", {"v"}
    elif re.fullmatch(rf"/api/v1/media/{MEDIA_ID}/content", path):
        category, allowed = "content", {"v"}
    elif re.fullmatch(rf"/api/v1/media/{MEDIA_ID}/progress", path):
        category, allowed = "progress", set()
    elif path == "/api/v1/state" or re.fullmatch(rf"/api/v1/jobs/{MEDIA_ID}", path):
        category, allowed = "state" if path == "/api/v1/state" else "job", set()
    elif path == "/api/v1/events":
        category, allowed = "events", set()
    elif path == "/api/v1/session":
        category, allowed = "session", set()
    else:
        raise Rejected(404, "接口不可用")

    try:
        pairs = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True,
                          encoding="utf-8", errors="strict", max_num_fields=12)
    except (ValueError, UnicodeError):
        raise Rejected(400, "请求参数无效") from None
    values = dict(pairs)
    if len(values) != len(pairs) or not set(values) <= allowed:
        raise Rejected(400, "请求参数无效")
    for key, value in pairs:
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise Rejected(400, "请求参数无效")
        valid = {
            "kind": lambda v: v in (("all", "video", "photo") if category == "messages" else ("video", "photo")),
            "q": lambda v: len(v) <= 300,
            "sort": lambda v: v in ("newest", "size"),
            "page": lambda v: bool(re.fullmatch(r"[1-9][0-9]{0,6}", v)),
            "pageSize": lambda v: v in (("50", "100", "200") if category == "messages" else ("24", "48", "96")),
            "continueWatching": lambda v: v in ("true", "false"),
            "v": lambda v: bool(re.fullmatch(r"[a-f0-9]{1,64}", v)),
            "status": lambda v: v in ("all", "downloaded", "missing", "downloading", "queued", "failed", "review"),
            "snapshotId": lambda v: bool(re.fullmatch(r"[A-Za-z0-9_-]{1,100}", v)),
        }[key](value)
        if not valid:
            raise Rejected(400, "请求参数无效")
    return path + ("?" + urlencode(pairs) if pairs else ""), category


def validate_progress(raw):
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError()
        return data

    try:
        data = json.loads(raw, object_pairs_hook=unique)
        if (not isinstance(data, dict) or set(data) != {"version", "positionMs", "completed"}
                or not isinstance(data["version"], str) or not re.fullmatch(r"[a-f0-9]{20}", data["version"])
                or type(data["positionMs"]) is not int or not 0 <= data["positionMs"] <= 365 * 24 * 3600 * 1000
                or type(data["completed"]) is not bool):
            raise ValueError()
    except (ValueError, UnicodeError, TypeError):
        raise Rejected(400, "播放进度无效") from None
    return json.dumps(data, separators=(",", ":")).encode()


class Upstream:
    """固定回环目标，不使用系统代理，也不跟随重定向。"""

    def __init__(self):
        self.token = None
        self.lock = threading.Lock()

    def request(self, method, target, headers=None, body=None):
        connection = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=15)
        try:
            connection.request(method, target, body=body, headers=headers or {})
            return connection, connection.getresponse()
        except Exception:
            connection.close()
            raise

    def refresh_token(self):
        with self.lock:
            connection, response = self.request("GET", "/api/v1/session")
            try:
                raw = response.read(4097)
                if response.status != 200 or len(raw) > 4096:
                    raise ValueError("本机服务未就绪")
                data = json.loads(raw)
                token = data.get("token") if isinstance(data, dict) else None
                if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
                    raise ValueError("本机服务未就绪")
                self.token = token
            finally:
                response.close()
                connection.close()
            return self.token


PAIR_PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,minimum-scale=1,user-scalable=no,viewport-fit=cover"><title>手机配对</title>
<style>html,body{touch-action:manipulation;-webkit-text-size-adjust:100%;overscroll-behavior:none}body{font:16px system-ui;max-width:24rem;margin:12vh auto;padding:1rem}
input,button{font:inherit;padding:.7rem;margin:.3rem 0}button{cursor:pointer}</style></head>
<body><h1>影库手机配对</h1><p>输入 Mac 终端显示的一次性八位配对码。</p>
<form method="post" action="/pair"><label>配对码
<input name="code" type="password" inputmode="numeric" autocomplete="one-time-code"
pattern="[0-9]{8}" maxlength="8" required></label><button type="submit">配对</button></form>
<p>{message}</p></body></html>"""


def clean_state(raw):
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid state")
    if isinstance(data.get("legacy"), dict):
        data["legacy"]["url"] = None
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


class MobileServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = False

    def __init__(self, interface, upstream, pairing):
        self.interface = interface
        self.upstream = upstream
        self.pairing = pairing
        self.clients = set()
        self.clients_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(32)
        super().__init__((str(interface.address), MOBILE_PORT), MobileHandler)
        self.authority = f"{interface.address}:{MOBILE_PORT}"

    def server_bind(self):
        # HTTPServer 默认会反向解析主机名，这里只绑定数字地址。
        import socketserver
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def peer_allowed(self, address):
        return self.interface.allows(address)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        with self.clients_lock:
            self.clients.add(request)
        try:
            super().process_request(request, client_address)
        except Exception:
            with self.clients_lock:
                self.clients.discard(request)
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.clients_lock:
                self.clients.discard(request)
            self.slots.release()

    def handle_error(self, request, client_address):
        # 不记录请求行、地址、Cookie 或异常内容。
        pass

    def revoke(self):
        self.pairing.revoke()
        with self.clients_lock:
            clients = tuple(self.clients)
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            client.close()


class MobileHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LocalMedia"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, format, *args):
        pass

    def handle_expect_100(self):
        self.started = False
        self.reply(417, b"Expectation rejected")
        return False

    def send_error(self, code, message=None, explain=None):
        self.started = False
        self.reply(code, b"Request rejected")

    def begin(self, status, headers):
        self.started = True
        self.close_connection = True
        self.send_response(status)
        for name, value in {**SECURITY_HEADERS, **headers, "Connection": "close"}.items():
            self.send_header(name, value)
        self.end_headers()

    def reply(self, status, body=b"", content_type="text/plain; charset=utf-8", extra=None):
        headers = {"Content-Type": content_type, "Content-Length": str(len(body)), **(extra or {})}
        self.begin(status, headers)
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def one_header(self, name, required=False):
        values = self.headers.get_all(name, [])
        if len(values) > 1 or (required and not values):
            raise Rejected(400, "请求头无效")
        return values[0] if values else ""

    def check_request(self):
        if not self.server.peer_allowed(self.client_address[0]):
            raise Rejected(403, "仅允许同一私有网段")
        if self.one_header("Host", True) != self.server.authority:
            raise Rejected(403, "请求来源无效")
        origin = self.one_header("Origin")
        expected = "http://" + self.server.authority
        if (origin and origin != expected) or (self.command == "POST" and origin != expected):
            raise Rejected(403, "请求来源无效")
        fetch_site = self.one_header("Sec-Fetch-Site")
        if fetch_site and fetch_site not in ("same-origin", "none"):
            raise Rejected(403, "拒绝跨站请求")
        words = self.requestline.split(" ")
        if len(words) != 3 or words[1] != self.path or words[2] not in ("HTTP/1.0", "HTTP/1.1"):
            raise Rejected(400, "请求地址无效")
        if self.one_header("Transfer-Encoding"):
            raise Rejected(400, "不支持分块请求")
        length = self.one_header("Content-Length")
        if self.command != "POST" and length not in ("", "0"):
            raise Rejected(400, "请求体无效")

    def body(self, content_type, limit):
        actual = self.one_header("Content-Type").split(";", 1)[0].strip().lower()
        length = self.one_header("Content-Length", True)
        if actual != content_type or not re.fullmatch(r"[0-9]{1,6}", length) or not 0 < int(length) <= limit:
            raise Rejected(400, "请求体无效")
        raw = self.rfile.read(int(length))
        if len(raw) != int(length):
            raise Rejected(400, "请求体不完整")
        return raw

    def mobile_cookie(self):
        value = self.one_header("Cookie")
        if len(value) > 4096:
            return ""
        jar = cookies.SimpleCookie()
        try:
            jar.load(value)
        except cookies.CookieError:
            return ""
        return jar[COOKIE_NAME].value if COOKIE_NAME in jar else ""

    def pair_page(self, status=200, message=""):
        self.reply(status, PAIR_PAGE.replace("{message}", message).encode(), "text/html; charset=utf-8")

    def handle_pair(self):
        if self.command in ("GET", "HEAD"):
            self.pair_page()
        elif self.command == "POST":
            raw = self.body("application/x-www-form-urlencoded", 128)
            try:
                fields = parse_qsl(raw.decode("ascii"), strict_parsing=True, max_num_fields=1)
            except (ValueError, UnicodeError):
                raise Rejected(400, "配对请求无效") from None
            if len(fields) != 1 or fields[0][0] != "code":
                raise Rejected(400, "配对请求无效")
            status, cookie = self.server.pairing.pair(fields[0][1], self.client_address[0])
            if status == 303:
                self.reply(303, extra={
                    "Location": "/",
                    "Set-Cookie": (f"{COOKIE_NAME}={cookie}; Path=/; HttpOnly; SameSite=Strict; "
                                   f"Max-Age={SESSION_SECONDS}"),
                })
            else:
                self.pair_page(status, "配对失败或已失效，请稍后重试或重新开启脚本。")

    def relay(self, target, category, raw=None):
        cookie = self.mobile_cookie()
        if not self.server.pairing.authorized(cookie, self.client_address[0]):
            raise Rejected(401, "配对已失效")
        headers = {}
        method = "HEAD" if self.command == "HEAD" and category == "content" else "GET"
        if category == "content":
            value = self.one_header("Range")
            if value:
                if not re.fullmatch(r"bytes=(?:[0-9]{1,20}-[0-9]{0,20}|-[0-9]{1,20})", value):
                    raise Rejected(400, "范围请求无效")
                headers["Range"] = value
            value = self.one_header("If-Range")
            if value:
                if not re.fullmatch(r'"[a-f0-9]{20}"', value):
                    raise Rejected(400, "范围版本无效")
                headers["If-Range"] = value
        if category == "progress":
            method = "POST"
            headers.update({"Content-Type": "application/json", "Origin": f"http://{UPSTREAM_HOST}:{UPSTREAM_PORT}",
                            "X-Local-Token": self.server.upstream.token})
        connection, response = self.server.upstream.request(method, target, headers, raw)
        try:
            if category == "progress" and response.status == 403:
                response.close()
                connection.close()
                headers["X-Local-Token"] = self.server.upstream.refresh_token()
                connection, response = self.server.upstream.request(method, target, headers, raw)
            if 300 <= response.status < 400:
                raise ValueError("upstream redirect")
            if category == "state" and response.status == 200:
                payload = response.read(MAX_STATE + 1)
                if len(payload) > MAX_STATE:
                    raise ValueError("state too large")
                if not self.server.pairing.authorized(cookie, self.client_address[0]):
                    raise Rejected(401, "配对已失效")
                self.reply(200, clean_state(payload), "application/json; charset=utf-8")
                return
            forwarded = {}
            for name in ("Content-Type", "Content-Length", "Accept-Ranges", "Content-Range", "ETag", "Retry-After"):
                value = response.getheader(name)
                if value and "\r" not in value and "\n" not in value:
                    if name in ("Content-Length", "Retry-After") and not re.fullmatch(r"[0-9]{1,20}", value):
                        continue
                    forwarded[name] = value
            if category == "events":
                forwarded.pop("Content-Length", None)
            if not self.server.pairing.authorized(cookie, self.client_address[0]):
                raise Rejected(401, "配对已失效")
            self.begin(response.status, forwarded)
            if self.command == "HEAD":
                return
            if category == "events" and response.status == 200:
                while self.server.pairing.authorized(cookie, self.client_address[0]):
                    line = response.readline(MAX_STATE + 1)
                    if not line or not self.server.pairing.authorized(cookie, self.client_address[0]):
                        break
                    if len(line) > MAX_STATE:
                        raise ValueError("event too large")
                    if line.startswith(b"data:"):
                        line = b"data: " + clean_state(line[5:].strip()) + b"\n"
                    self.wfile.write(line)
                    self.wfile.flush()
            else:
                while self.server.pairing.authorized(cookie, self.client_address[0]):
                    chunk = response.read1(64 * 1024)
                    if not chunk or not self.server.pairing.authorized(cookie, self.client_address[0]):
                        break
                    self.wfile.write(chunk)
        finally:
            response.close()
            connection.close()

    def dispatch(self):
        self.started = False
        try:
            self.check_request()
            if self.path == "/pair":
                self.handle_pair()
                return
            cookie = self.mobile_cookie()
            if not self.server.pairing.authorized(cookie, self.client_address[0]):
                if self.path in ("/", "/index.html") and self.command in ("GET", "HEAD"):
                    self.reply(303, extra={"Location": "/pair"})
                else:
                    self.reply(401, b"Pairing required")
                return
            target, category = route_target(self.path)
            if self.command == "POST":
                if category != "progress" or not self.server.pairing.valid_csrf(self.one_header("X-Local-Token")):
                    raise Rejected(403, "手机仅允许保存播放进度")
                raw = validate_progress(self.body("application/json", 1024))
                self.relay(target, category, raw)
            elif category == "progress":
                raise Rejected(405, "请求方法不可用")
            elif category == "session":
                token = self.server.pairing.session_token()
                if not token:
                    raise Rejected(401, "配对已失效")
                self.reply(200, json.dumps({"token": token}).encode(), "application/json")
            else:
                self.relay(target, category)
        except Rejected as exc:
            if not self.started:
                self.reply(exc.status, exc.message.encode())
        except (OSError, ValueError, UnicodeError, http.client.HTTPException):
            if not self.started:
                self.reply(502, b"Local service unavailable")

    do_GET = do_HEAD = do_POST = dispatch

    def method_not_allowed(self):
        self.started = False
        self.reply(405, b"Method not allowed")

    do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_CONNECT = do_TRACE = method_not_allowed


def choose_interface(interfaces):
    if len(interfaces) == 1:
        return interfaces[0]
    for index, interface in enumerate(interfaces, 1):
        print(f"{index}. {interface.name}  {interface.address}  {interface.network}")
    choice = input("请选择手机所在的可信局域网网卡编号：").strip()
    if not choice.isdigit() or not 1 <= int(choice) <= len(interfaces):
        raise ValueError("未选择有效网卡")
    return interfaces[int(choice) - 1]


def main():
    if sys.platform != "darwin" or not sys.stdin.isatty() or not sys.stdout.isatty():
        print("请在 Mac 的本机终端双击「开启手机访问.command」。", file=sys.stderr)
        return 1
    if not DIST_INDEX.is_file():
        print("前端构建尚未就绪，请先完成 code/front/dist 的构建并启动主服务。", file=sys.stderr)
        return 1
    server = None
    try:
        result = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, check=True, timeout=5)
        interfaces = parse_interfaces(result.stdout)
        if not interfaces:
            print("没有可用的私有局域网 en 网卡。", file=sys.stderr)
            return 1
        interface = choose_interface(interfaces)
        upstream = Upstream()
        upstream.refresh_token()
        pairing = Pairing()
        server = MobileServer(interface, upstream, pairing)
        server.timeout = 0.25
        stopping = False

        def stop(signum, frame):
            nonlocal stopping
            stopping = True

        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, stop)
        print("\n仅供同一可信局域网临时使用，HTTP 传输未加密。")
        print(f"手机地址  http://{server.authority}/")
        print(f"一次性配对码  {pairing.code}  （5 分钟内使用）")
        print("配对后最多使用 4 小时。按 Ctrl+C 或关闭此终端立即停止。", flush=True)
        while not stopping and pairing.active():
            server.handle_request()
    except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError, EOFError):
        print("无法开启手机访问，请检查主服务、可信网卡及 8766 端口。", file=sys.stderr)
        return 1
    finally:
        if server is not None:
            server.revoke()
            server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
