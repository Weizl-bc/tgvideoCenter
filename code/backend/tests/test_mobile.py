"""使用 socketpair 模拟 HTTP，不绑定网卡，不访问主服务及下载任务。"""

import http.client
import io
import ipaddress
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest

from localmedia import mobile


FID = "a" * 32
VERSION = "b" * 20
LOCAL_TOKEN = "L" * 43
MEDIA = b"0123456789"


class SimulatedHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def send_data(self, status, body, content_type="application/json", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.close_connection = True

    def record(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.server.calls.append((self.command, self.path, dict(self.headers), raw))

    def do_GET(self):
        self.record()
        if self.path == "/api/v1/session":
            self.send_data(200, json.dumps({"token": self.server.token}).encode())
        elif self.path == "/api/v1/state":
            self.send_data(200, b'{"legacy":{"url":"http://127.0.0.1:9999"},"volume":{"online":true}}',
                           extra={"Set-Cookie": "upstream=secret"})
        elif self.path == "/api/v1/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()

            def chunk(data):
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

            try:
                chunk(b'id: 1\nevent: state\ndata: {"legacy":{"url":"private"}}\n\n')
                while not self.server.stop_events.wait(0.05):
                    chunk(b": heartbeat\n\n")
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass
            self.close_connection = True
        elif self.path in (f"/api/v1/media/{FID}/content", f"/api/v1/media/{FID}/content?v={VERSION}"):
            if self.headers.get("Range") == "bytes=2-5":
                self.send_data(206, MEDIA[2:6], "video/mp4", {
                    "Accept-Ranges": "bytes", "Content-Range": "bytes 2-5/10", "ETag": f'"{VERSION}"',
                })
            else:
                self.send_data(200, MEDIA, "video/mp4", {"Accept-Ranges": "bytes"})
        elif self.path == "/assets/redirect.js":
            self.send_data(302, b"", extra={"Location": "http://example.invalid/"})
        else:
            self.send_data(200, b"{}", extra={"Set-Cookie": "upstream=secret"})

    do_HEAD = do_GET

    def do_POST(self):
        self.record()
        if (self.headers.get("X-Local-Token") != self.server.token
                or self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}"):
            self.send_data(403, b"{}")
        else:
            self.send_data(200, b'{"ok":true}')


class SimulatedProxy(mobile.MobileServer):
    """复用请求处理和连接关闭逻辑，使用虚拟私网来源。"""
    def __init__(self, upstream, pairing):
        self.interface = mobile.Interface("en0", ipaddress.IPv4Address("192.168.50.2"),
                                          ipaddress.IPv4Network("192.168.50.0/24"))
        self.upstream = upstream
        self.pairing = pairing
        self.clients = set()
        self.clients_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(32)
        self.RequestHandlerClass = mobile.MobileHandler
        self.authority = "192.168.50.2:8766"
        self.server_port = 8766

    def connect(self):
        client, server = socket.socketpair()
        client.settimeout(3)
        self.process_request(server, ("192.168.50.9", 12345))
        return client


@pytest.fixture
def proxy(monkeypatch):
    upstream = SimpleNamespace(calls=[], token=LOCAL_TOKEN, stop_events=threading.Event(),
                               server_port=mobile.UPSTREAM_PORT)
    threads = []

    def connect(connection):
        assert (connection.host, connection.port) == (mobile.UPSTREAM_HOST, mobile.UPSTREAM_PORT)
        client, server = socket.socketpair()
        client.settimeout(3)
        server.settimeout(5)
        connection.sock = client

        def handle():
            try:
                SimulatedHandler(server, ("127.0.0.1", 12345), upstream)
            finally:
                server.close()

        thread = threading.Thread(target=handle, daemon=True)
        threads.append(thread)
        thread.start()

    monkeypatch.setattr(http.client.HTTPConnection, "connect", connect)
    client = mobile.Upstream()
    client.refresh_token()
    pairing = mobile.Pairing()
    server = SimulatedProxy(client, pairing)
    try:
        yield server, upstream, pairing
    finally:
        server.revoke()
        upstream.stop_events.set()
        for thread in threads:
            thread.join(timeout=2)


def connection_to(server):
    connection = http.client.HTTPConnection("192.168.50.2", server.server_port, timeout=3)
    connection.sock = server.connect()
    return connection


def request(server, method, path, body=None, headers=None):
    connection = connection_to(server)
    try:
        # 合并请求头和小请求体，避免服务提前拒绝后客户端发送请求体时遇到断管。
        chunks = []
        connection.send = chunks.append
        connection.request(method, path, body=body, headers=headers or {})
        connection.sock.sendall(b"".join(chunks))
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def pair_phone(server, pairing):
    code = pairing.code
    status, headers, _ = request(server, "POST", "/pair", f"code={code}", {
        "Origin": "http://" + server.authority, "Content-Type": "application/x-www-form-urlencoded",
    })
    assert status == 303
    assert headers["Location"] == "/"
    assert "HttpOnly" in headers["Set-Cookie"] and "SameSite=Strict" in headers["Set-Cookie"]
    return headers["Set-Cookie"].split(";", 1)[0]


def test_private_interfaces_and_subnets():
    interfaces = mobile.parse_interfaces("""
en0: flags=8863<UP,BROADCAST,RUNNING,MULTICAST> mtu 1500
    inet 192.168.50.2 netmask 0xffffff00 broadcast 192.168.50.255
en1: flags=8863<UP,BROADCAST,RUNNING,MULTICAST> mtu 1500
    inet 10.1.2.3 netmask 255.255.0.0
en2: flags=8863<UP,BROADCAST,RUNNING,MULTICAST> mtu 1500
    inet 8.8.8.8 netmask 0xffffff00
en3: flags=8863<UP,BROADCAST,RUNNING,MULTICAST> mtu 1500
    inet 192.168.1.2 netmask 0xff00ff00
utun1: flags=8863<UP,POINTOPOINT,RUNNING> mtu 1500
    inet 10.2.3.4 netmask 0xffffff00
en4: flags=1<UP> mtu 1500
    inet 192.168.2.2 netmask 0xffffff00
""")
    assert [item.name for item in interfaces] == ["en0", "en1"]
    interface = interfaces[0]
    assert interface.allows("192.168.50.9")
    for address in ("192.168.51.9", "8.8.8.8", "127.0.0.1", "192.168.50.0", "192.168.50.255", "::1"):
        assert not interface.allows(address)
    with pytest.raises(ValueError):
        mobile.Interface("en0", ipaddress.IPv4Address("8.8.8.8"), ipaddress.IPv4Network("8.8.8.0/24"))
    with pytest.raises(ValueError):
        mobile.Interface("en0", ipaddress.IPv4Address("10.1.2.3"), ipaddress.IPv4Network("10.0.0.0/7"))


def test_proxy_selects_only_private_interface(monkeypatch):
    bindings = []

    def capture_server_init(server, address, handler):
        bindings.append((address, handler))

    monkeypatch.setattr(mobile.ThreadingHTTPServer, "__init__", capture_server_init)
    interface = mobile.Interface("en0", ipaddress.IPv4Address("192.168.50.2"),
                                 ipaddress.IPv4Network("192.168.50.0/24"))
    server = mobile.MobileServer(interface, mobile.Upstream(), mobile.Pairing())
    assert bindings == [(("192.168.50.2", 8766), mobile.MobileHandler)]
    assert server.authority == "192.168.50.2:8766"


def test_manual_lifecycle_revokes_on_stop(monkeypatch):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    terminal = Terminal()
    signals = {}
    actions = []

    class FakeUpstream:
        def refresh_token(self):
            actions.append("ready")

    class FakeServer:
        authority = "192.168.50.2:8766"

        def __init__(self, interface, upstream, pairing):
            actions.append(("bind", str(interface.address)))

        def handle_request(self):
            signals[mobile.signal.SIGTERM](mobile.signal.SIGTERM, None)

        def revoke(self):
            actions.append("revoke")

        def server_close(self):
            actions.append("close")

    output = "en0: flags=8863<UP,RUNNING> mtu 1500\n    inet 192.168.50.2 netmask 0xffffff00\n"
    with monkeypatch.context() as patch:
        patch.setattr(mobile.sys, "platform", "darwin")
        patch.setattr(mobile.sys, "stdin", Terminal())
        patch.setattr(mobile.sys, "stdout", terminal)
        patch.setattr(mobile, "DIST_INDEX", SimpleNamespace(is_file=lambda: True))
        patch.setattr(mobile.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=output))
        patch.setattr(mobile, "Upstream", FakeUpstream)
        patch.setattr(mobile, "MobileServer", FakeServer)
        patch.setattr(mobile.signal, "signal", lambda sig, handler: signals.update({sig: handler}))
        assert mobile.main() == 0
    assert actions == ["ready", ("bind", "192.168.50.2"), "revoke", "close"]
    assert "http://192.168.50.2:8766/" in terminal.getvalue()
    assert "一次性配对码" in terminal.getvalue()


def test_pairing_limits_expiry_and_revocation():
    now = [0]
    pairing = mobile.Pairing(clock=lambda: now[0])
    code = pairing.code
    assert pairing.active()
    wrong = "00000000" if code != "00000000" else "11111111"
    for _ in range(5):
        assert pairing.pair(wrong, "192.168.50.9")[0] == 403
    assert pairing.pair(code, "192.168.50.9")[0] == 429
    now[0] = 60
    status, cookie = pairing.pair(code, "192.168.50.9")
    assert status == 303
    assert pairing.active()
    assert pairing.authorized(cookie, "192.168.50.9")
    assert not pairing.authorized(cookie, "192.168.50.10")
    assert pairing.pair(code, "192.168.50.9")[0] == 403
    now[0] += mobile.SESSION_SECONDS
    assert not pairing.authorized(cookie, "192.168.50.9")
    assert not pairing.active()
    expired = mobile.Pairing(clock=lambda: now[0])
    code = expired.code
    now[0] += mobile.PAIR_SECONDS
    assert expired.pair(code, "192.168.50.9")[0] == 403
    assert not expired.active()
    limited = mobile.Pairing(clock=lambda: now[0])
    wrong = "00000000" if limited.code != "00000000" else "11111111"
    for _ in range(4):
        for _ in range(5):
            assert limited.pair(wrong, "192.168.50.9")[0] == 403
        now[0] += 60
    assert not limited.active()
    pairing.revoke()
    assert pairing.session_token() is None


def test_pairing_and_request_boundaries(proxy, capsys):
    server, upstream, pairing = proxy
    code = pairing.code
    assert request(server, "GET", "/")[0] == 303
    assert request(server, "GET", "/pair")[0] == 200
    assert request(server, "GET", "/api/v1/state")[0] == 401
    assert request(server, "POST", "/pair", f"code={code}", {
        "Origin": "http://evil.invalid", "Content-Type": "application/x-www-form-urlencoded",
    })[0] == 403
    cookie = pair_phone(server, pairing)
    base = {"Cookie": cookie}
    assert request(server, "GET", "/", headers=base)[0] == 200
    assert request(server, "GET", "/api/v1/state", headers={**base, "Host": "evil.invalid"})[0] == 403
    assert request(server, "GET", "/api/v1/state", headers={**base, "Origin": "http://evil.invalid"})[0] == 403
    assert request(server, "GET", "/api/v1/state", headers={**base, "Sec-Fetch-Site": "cross-site"})[0] == 403
    allowed = server.peer_allowed
    server.peer_allowed = lambda address: False
    try:
        assert request(server, "GET", "/api/v1/state", headers={**base, "X-Forwarded-For": "192.168.50.9"})[0] == 403
    finally:
        server.peer_allowed = allowed
    status, headers, body = request(server, "GET", "/api/v1/state", headers=base)
    assert status == 200 and json.loads(body)["legacy"]["url"] is None
    assert "Set-Cookie" not in headers
    assert headers["Cache-Control"] == "no-store"
    assert LOCAL_TOKEN.encode() not in body
    captured = capsys.readouterr()
    assert not captured.out and not captured.err
    assert code not in captured.out + captured.err
    assert cookie not in captured.out + captured.err
    assert LOCAL_TOKEN not in captured.out + captured.err
    assert all("/pair" != path for _, path, _, _ in upstream.calls)


def test_allowlist_ranges_and_blocked_operations(proxy):
    server, upstream, pairing = proxy
    headers = {"Cookie": pair_phone(server, pairing)}
    assert request(server, "GET", "/assets/index-abc.js", headers=headers)[0] == 200
    assert request(server, "GET", "/api/v1/library?kind=video&q=%E4%B8%AD&page=1&pageSize=24",
                   headers=headers)[0] == 200
    assert request(server, "GET", "/api/v1/channel/messages?kind=all&status=missing&page=1&pageSize=50",
                   headers=headers)[0] == 200
    assert request(server, "HEAD", "/api/v1/state", headers=headers)[2] == b""
    status, response_headers, body = request(server, "GET", f"/api/v1/media/{FID}/content",
                                             headers={**headers, "Range": "bytes=2-5"})
    assert (status, body) == (206, b"2345")
    assert response_headers["Content-Range"] == "bytes 2-5/10"
    assert request(server, "GET", f"/api/v1/media/{FID}/content", headers=headers)[2] == MEDIA
    assert request(server, "GET", f"/api/v1/media/{FID}/content?v={VERSION}",
                   headers={**headers, "Range": "bytes=2-5"})[2] == b"2345"
    assert request(server, "HEAD", f"/api/v1/media/{FID}/content", headers=headers)[2] == b""
    assert request(server, "GET", f"/api/v1/media/{FID}/content",
                   headers={**headers, "Range": "bytes=0-1,4-5"})[0] == 400
    assert request(server, "GET", "/assets/redirect.js", headers=headers)[0] == 502
    before = len(upstream.calls)
    for path in ("/api/v1/jobs/download", "/api/v1/jobs/scan", "/api/v1/control/takeover",
                 f"/api/v1/media/{FID}/open", f"/api/v1/media/{FID}/reveal",
                 f"/api/v1/jobs/{FID}/resume", "/api/v1/channel/match"):
        assert request(server, "POST", path, b"{}", {
            **headers, "Origin": "http://" + server.authority, "Content-Type": "application/json",
        })[0] in (403, 404)
    for path in ("/api/v1/session?next=http://evil.invalid", "/assets/%2e%2e/index.html",
                 "/api/v1/library?kind=video&kind=photo", "/api/v1/library?url=http://evil.invalid",
                 "/api/v1/media/../../session"):
        assert request(server, "GET", path, headers=headers)[0] in (400, 404)
    assert len(upstream.calls) == before


def test_progress_uses_local_token_only_on_server(proxy):
    server, upstream, pairing = proxy
    headers = {"Cookie": pair_phone(server, pairing)}
    status, _, body = request(server, "GET", "/api/v1/session", headers=headers)
    csrf = json.loads(body)["token"]
    assert status == 200 and csrf != LOCAL_TOKEN
    payload = json.dumps({"version": VERSION, "positionMs": 1234, "completed": False}).encode()
    write_headers = {**headers, "Origin": "http://" + server.authority, "Content-Type": "application/json",
                     "X-Local-Token": csrf}
    path = f"/api/v1/media/{FID}/progress"
    assert request(server, "POST", path, payload, {**write_headers, "Origin": "http://evil.invalid"})[0] == 403
    assert request(server, "POST", path, payload, {**write_headers, "X-Local-Token": LOCAL_TOKEN})[0] == 403
    assert request(server, "POST", path, b'{"positionMs":-1}', write_headers)[0] == 400
    upstream.token = "N" * 43
    assert request(server, "POST", path, payload, write_headers)[0] == 200
    posts = [call for call in upstream.calls if call[0] == "POST"]
    assert len(posts) == 2
    assert posts[-1][2]["X-Local-Token"] == upstream.token
    assert "Cookie" not in posts[-1][2]
    assert json.loads(posts[-1][3])["positionMs"] == 1234


def test_events_are_sanitized_and_revoked(proxy):
    server, _, pairing = proxy
    cookie = pair_phone(server, pairing)
    connection = connection_to(server)
    try:
        connection.request("GET", "/api/v1/events", headers={"Cookie": cookie})
        response = connection.getresponse()
        assert response.status == 200
        assert response.readline() == b"id: 1\n"
        assert response.readline() == b"event: state\n"
        assert json.loads(response.readline()[5:])["legacy"]["url"] is None
        server.revoke()
        assert request(server, "GET", "/api/v1/state", headers={"Cookie": cookie})[0] == 401
        try:
            response.read()
        except (ConnectionResetError, http.client.IncompleteRead):
            pass
    finally:
        connection.close()
