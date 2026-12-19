"""End-to-end tests: real taphook servers, a real mock upstream, real sockets."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import socket
import sqlite3
import struct
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from dataclasses import dataclass
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from taphook.api import check_access
from taphook.cli import build_parser, format_log_line, main, startup_banner
from taphook.compression import decode_body
from taphook.config import RequestError
from taphook.db import MEMORY, RequestRecord, RequestStore
from taphook.server import ServerConfig, TaphookServer
from taphook.stats import compute_stats, percentile

BINARY = bytes(range(256)) * 4


@dataclass
class Received:
    method: str
    path: str
    headers: list[tuple[str, str]]
    body: bytes


@dataclass
class Response:
    status: int
    headers: http.client.HTTPMessage
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


class Upstream(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.received: list[Received] = []
        super().__init__(("127.0.0.1", 0), UpstreamHandler)


class UpstreamHandler(BaseHTTPRequestHandler):
    server: Upstream

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _handle(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.received.append(
            Received(self.command, self.path, list(self.headers.items()), body))
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(418 if self.path.startswith("/teapot") else 201)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Set-Cookie", "a=1")
        self.send_header("Set-Cookie", "b=2")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _handle


def start(server: ThreadingHTTPServer) -> None:
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()


# Nothing listens on port 1, so connecting is refused at once on every system.
# A port that was just released is not safe: the server under test could take it.
REFUSED_URL = "http://127.0.0.1:1"


class TaphookTestCase(unittest.TestCase):
    def upstream(self) -> tuple[Upstream, str]:
        server = Upstream()
        start(server)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_port}"

    def taphook(self, forward: str | None = None, timeout: float = 5.0,
                max_requests: int = 500) -> TaphookServer:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = RequestStore(Path(temp.name) / "requests.db", max_requests)
        self.addCleanup(store.close)
        server = TaphookServer(ServerConfig(port=0, forward=forward, timeout=timeout), store)
        start(server)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def call(self, server: TaphookServer, method: str, path: str, body: bytes | None = None,
             headers: dict[str, str] | None = None) -> Response:
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return Response(response.status, response.headers, response.read())
        finally:
            connection.close()

    def listing(self, server: TaphookServer, query: str = "") -> list[dict[str, Any]]:
        response = self.call(server, "GET", "/_taphook/api/requests" + query)
        self.assertEqual(response.status, 200)
        return list(response.json()["requests"])

    def detail(self, server: TaphookServer, request_id: str) -> dict[str, Any]:
        return dict(self.call(server, "GET", f"/_taphook/api/requests/{request_id}").json())

    def export(self, server: TaphookServer, query: str = "") -> dict[str, Any]:
        return dict(self.call(server, "GET", "/_taphook/api/export" + query).json())

    def load(self, server: TaphookServer, data: object) -> int:
        return self.call(server, "POST", "/_taphook/api/import", json.dumps(data).encode()).status

    def replay(self, server: TaphookServer, request_id: str,
               options: dict[str, Any] | None = None) -> Response:
        return self.call(server, "POST", f"/_taphook/api/replay/{request_id}",
                         json.dumps(options or {}).encode(),
                         {"Content-Type": "application/json"})


class CaptureTests(TaphookTestCase):
    def test_capture_only_stores_request(self) -> None:
        box = self.taphook()
        response = self.call(box, "POST", "/api/webhooks/stripe?a=1&a=2", b'{"ok": true}',
                             {"Content-Type": "application/json", "X-Sig": "abc"})
        self.assertEqual(response.status, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "captured")
        self.assertEqual(payload["dashboard"], f"http://localhost:{box.server_port}/_taphook")

        stored = self.detail(box, payload["id"])
        self.assertEqual(stored["method"], "POST")
        self.assertEqual(stored["path"], "/api/webhooks/stripe")
        self.assertEqual(stored["query_string"], "a=1&a=2")
        self.assertIn(["X-Sig", "abc"], stored["headers"])
        self.assertEqual(stored["body"]["text"], '{"ok": true}')
        self.assertIsNone(stored["upstream"])

    def test_user_routes_do_not_collide_with_dashboard(self) -> None:
        box = self.taphook()
        for path in ("/_ui", "/api/requests", "/_taphooks"):
            self.assertEqual(self.call(box, "GET", path).json()["status"], "captured")
        self.assertEqual(len(self.listing(box)), 3)

    def test_unusual_methods_and_chunked_bodies(self) -> None:
        box = self.taphook()
        self.assertEqual(self.call(box, "PROPFIND", "/dav").status, 200)
        connection = http.client.HTTPConnection("127.0.0.1", box.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("POST", "/chunked", body=iter([b"hello ", b"world"]),
                           encode_chunked=True)
        request_id = json.loads(connection.getresponse().read())["id"]
        self.assertEqual(self.detail(box, request_id)["body"]["text"], "hello world")

    def test_oversized_body_is_rejected(self) -> None:
        box = self.taphook()
        with socket.create_connection(("127.0.0.1", box.server_port), timeout=5) as sock:
            sock.sendall(b"POST /big HTTP/1.1\r\nHost: localhost\r\n"
                         b"Content-Length: 999999999\r\n\r\n")
            self.assertIn(b" 413 ", sock.recv(1024))
        self.assertEqual(self.listing(box), [])

    def send_chunked(self, box: TaphookServer, path: str, size: int) -> bytes:
        """Send a chunked body and return the reply.

        The server may answer 413 and hang up while the body is still being sent.
        Windows then resets the connection and drops unread data, so the reply is
        read on its own thread while the body goes out.
        """
        reply = bytearray()
        with socket.create_connection(("127.0.0.1", box.server_port), timeout=20) as sock:
            def read_reply() -> None:
                try:
                    while chunk := sock.recv(4096):
                        reply.extend(chunk)
                except OSError:
                    pass

            reader = threading.Thread(target=read_reply, daemon=True)
            reader.start()
            try:
                sock.sendall(f"POST {path} HTTP/1.1\r\nHost: localhost\r\n"
                             "Transfer-Encoding: chunked\r\n\r\n".encode())
                piece = b"a" * (1024 * 1024)
                for _ in range(size // len(piece)):
                    sock.sendall(b"%X\r\n%s\r\n" % (len(piece), piece))
                sock.sendall(b"0\r\n\r\n")
            except OSError:
                pass
            reader.join(timeout=10)
        return bytes(reply)

    def test_chunked_bodies_follow_the_same_limits_as_sized_ones(self) -> None:
        box = self.taphook()
        reply = self.send_chunked(box, "/big", 11 * 1024 * 1024)
        self.assertIn(b" 413 ", reply)
        self.assertIn(b"10 MiB", reply)
        self.assertEqual(self.listing(box), [])
        # Imports may be up to 20 MiB. The content is invalid JSON, so a 400 (not a 413)
        # shows that the whole body was accepted and parsed.
        reply = self.send_chunked(box, "/_taphook/api/import", 12 * 1024 * 1024)
        self.assertIn(b" 400 ", reply)
        self.assertIn(b"could not import", reply)
        self.assertIn(b" 413 ", self.send_chunked(box, "/_taphook/api/import",
                                                  21 * 1024 * 1024))

    def test_binary_and_unicode_fidelity(self) -> None:
        upstream, url = self.upstream()
        box = self.taphook(forward=url)
        echoed = self.call(box, "POST", "/bin", BINARY)
        self.assertEqual(echoed.body, BINARY)
        self.assertEqual(upstream.received[-1].body, BINARY)

        unicode_body = json.dumps({"name": "héllo ☃"}, ensure_ascii=False).encode()
        self.call(box, "POST", "/text", unicode_body)
        text, binary = self.listing(box)
        self.assertEqual(self.detail(box, text["id"])["body"]["text"].encode(), unicode_body)
        stored = self.detail(box, binary["id"])["body"]
        self.assertTrue(stored["is_binary"])
        self.assertEqual(stored["size"], len(BINARY))
        self.assertEqual(binary["size"], len(BINARY))
        record = box.store.get(binary["id"])
        assert record is not None
        self.assertEqual(record.body, BINARY)


class ForwardTests(TaphookTestCase):
    def test_forwards_request_and_returns_response_verbatim(self) -> None:
        upstream, url = self.upstream()
        box = self.taphook(forward=url + "/base")
        response = self.call(box, "PUT", "/things/1?x=%20y", b"data", {
            "X-Custom-CASE": "v", "Connection": "keep-alive, X-Secret-Hop", "X-Secret-Hop": "1"})
        self.assertEqual(response.status, 201)
        self.assertEqual(response.body, b"data")
        self.assertEqual(response.headers.get_all("Set-Cookie"), ["a=1", "b=2"])

        seen = upstream.received[0]
        self.assertEqual((seen.method, seen.path, seen.body),
                         ("PUT", "/base/things/1?x=%20y", b"data"))
        headers = dict(seen.headers)
        self.assertEqual(headers["X-Custom-CASE"], "v")
        self.assertEqual(headers["Host"], url.removeprefix("http://"))
        self.assertNotIn("X-Secret-Hop", headers)
        self.assertNotIn("Connection", headers)
        self.assertEqual(self.listing(box)[0]["status"], 201)

    def test_error_statuses_redirects_and_head_pass_through(self) -> None:
        upstream, url = self.upstream()
        box = self.taphook(forward=url)
        self.assertEqual(self.call(box, "GET", "/teapot").status, 418)
        redirect = self.call(box, "GET", "/redirect")
        self.assertEqual((redirect.status, redirect.headers["Location"]), (302, "/elsewhere"))
        head = self.call(box, "HEAD", "/thing")
        self.assertEqual((head.status, head.body), (201, b""))
        self.assertEqual(len(upstream.received), 3)

    def test_connection_refused_returns_502_and_still_saves(self) -> None:
        box = self.taphook(forward=REFUSED_URL)
        response = self.call(box, "POST", "/hook", b"keep me")
        self.assertEqual(response.status, 502)
        self.assertEqual(response.json()["error"], "forwarding_failed")
        stored = self.detail(box, response.json()["id"])
        self.assertEqual(stored["body"]["text"], "keep me")
        self.assertEqual(stored["status"], 502)
        self.assertIsNone(stored["upstream"]["status"])
        self.assertIn("ConnectionRefusedError", stored["upstream"]["error"])

    def test_upstream_timeout_returns_504(self) -> None:
        with socket.socket() as silent:  # Accepts connections but never replies.
            silent.bind(("127.0.0.1", 0))
            silent.listen()
            box = self.taphook(forward=f"http://127.0.0.1:{silent.getsockname()[1]}",
                               timeout=0.2)
            self.assertEqual(self.call(box, "POST", "/slow", b"x").status, 504)
        self.assertEqual(self.listing(box)[0]["status"], 504)


class ApiTests(TaphookTestCase):
    def test_search_and_method_filters(self) -> None:
        box = self.taphook()
        self.call(box, "POST", "/stripe", b'{"event": "Invoice.Paid"}')
        self.call(box, "GET", "/github/push")
        self.call(box, "DELETE", "/github/branch")

        def paths(query: str) -> list[str]:
            return [item["path"] for item in self.listing(box, query)]

        self.assertEqual(paths("?q=invoice.paid"), ["/stripe"])
        self.assertEqual(paths("?q=github"), ["/github/branch", "/github/push"])
        self.assertEqual(paths("?q=delete"), ["/github/branch"])
        self.assertEqual(paths("?method=get"), ["/github/push"])
        self.assertEqual(paths("?q=github&method=DELETE"), ["/github/branch"])
        self.assertEqual(len(paths("?method=ALL")), 3)
        self.assertEqual(paths("?q=nothing-here"), [])

    def test_edit_and_replay(self) -> None:
        upstream, url = self.upstream()
        box = self.taphook()
        original = self.call(box, "POST", "/hook", b'{"n": 1}',
                             {"Content-Type": "application/json"}).json()["id"]
        response = self.replay(box, original, {
            "target_url": url + "/edited?v=2", "method": "patch",
            "headers": {"X-Edited": "yes"}, "body": '{"n": 2}'})
        self.assertEqual(response.status, 200)
        result = response.json()
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], 201)
        seen = upstream.received[0]
        self.assertEqual((seen.method, seen.path, seen.body),
                         ("PATCH", "/edited?v=2", b'{"n": 2}'))
        self.assertEqual(dict(seen.headers)["X-Edited"], "yes")

        newest, oldest = self.listing(box)
        self.assertEqual((newest["id"], newest["is_replay"]), (result["id"], True))
        self.assertEqual((newest["path"], newest["query_string"]), ("/edited", "v=2"))
        self.assertFalse(oldest["is_replay"])
        self.assertEqual(self.detail(box, original)["body"]["text"], '{"n": 1}')

    def test_one_click_replay_uses_forward_target(self) -> None:
        upstream, url = self.upstream()
        box = self.taphook(forward=url)
        self.call(box, "POST", "/bin?q=1", BINARY)
        response = self.replay(box, self.listing(box)[0]["id"])
        self.assertEqual(response.status, 200)
        self.assertEqual(upstream.received[1].path, "/bin?q=1")
        self.assertEqual(upstream.received[1].body, BINARY)

    def test_replay_errors(self) -> None:
        box = self.taphook()
        request_id = self.call(box, "POST", "/x", b"1").json()["id"]
        self.assertEqual(self.replay(box, request_id).status, 400)  # No target.
        self.assertEqual(self.replay(box, "missing").status, 404)
        for options in ({"target_url": "ftp://x"}, {"method": "BAD METHOD"},
                        {"headers": {"X": "a\r\nb"}}, {"surprise": 1}):
            with self.subTest(options=options):
                self.assertEqual(self.replay(box, request_id, options).status, 400)
        down = self.replay(box, request_id,
                           {"target_url": REFUSED_URL + "/"})
        self.assertEqual((down.status, down.json()["ok"]), (502, False))
        self.assertEqual(len(self.listing(box)), 2)

    def test_clear_all(self) -> None:
        box = self.taphook()
        self.call(box, "POST", "/a")
        self.call(box, "POST", "/b")
        response = self.call(box, "DELETE", "/_taphook/api/requests")
        self.assertEqual(response.json(), {"status": "cleared", "deleted": 2})
        self.assertEqual(self.listing(box), [])

    def test_dashboard_html(self) -> None:
        box = self.taphook()
        for path in ("/_taphook", "/_taphook/"):
            response = self.call(box, "GET", path)
            self.assertEqual(response.status, 200)
            self.assertIn("text/html", response.headers["Content-Type"])
            self.assertIn(b"Copy as cURL", response.body)
            self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
        self.assertEqual(self.listing(box), [])

    def test_blocks_other_origins_and_tunnels(self) -> None:
        box = self.taphook()
        api = "/_taphook/api/requests"
        for headers in ({"Host": "attacker.example"}, {"X-Forwarded-For": "203.0.113.9"}):
            self.assertEqual(self.call(box, "GET", api, headers=headers).status, 403)
        self.assertEqual(
            self.call(box, "DELETE", api, headers={"Origin": "https://evil.example"}).status, 403)
        same = f"http://127.0.0.1:{box.server_port}"
        self.assertEqual(self.call(box, "DELETE", api, headers={"Origin": same}).status, 200)
        # Webhooks themselves are accepted from anywhere.
        self.assertEqual(
            self.call(box, "POST", "/hook", headers={"Host": "x.example"}).status, 200)


class DashboardAccessTests(unittest.TestCase):
    """Who may open the dashboard, with and without --allow-remote-dashboard."""

    def decide(self, *, remote_flag: bool, client: str = "127.0.0.1", host: str = "localhost:4040",
               headers: dict[str, str] | None = None, bound: str = "127.0.0.1") -> int:
        message = EmailMessage()
        message["Host"] = host
        for name, value in (headers or {}).items():
            message[name] = value
        config = ServerConfig(host=bound, allow_remote_dashboard=remote_flag)
        handler = SimpleNamespace(
            server=SimpleNamespace(config=config),
            client_address=(client, 50000), headers=message, command="GET",
            path="/_taphook/api/requests")
        try:
            check_access(cast(Any, handler))
        except RequestError as error:
            return error.status
        return 200

    def test_access_rules_match_the_documentation(self) -> None:
        cases: list[tuple[str, dict[str, Any], int, int]] = [
            # description, arguments, status without the flag, status with it
            ("this computer", {}, 200, 200),
            ("this computer, IPv6", {"client": "::1", "host": "[::1]:4040"}, 200, 200),
            ("another computer by IP address",
             {"client": "192.168.1.9", "host": "192.168.1.20:4040"}, 403, 200),
            ("another computer by host name",
             {"client": "192.168.1.9", "host": "box.example:4040"}, 403, 403),
            ("this computer by host name", {"host": "box.example:4040"}, 403, 403),
            ("through a reverse proxy",
             {"headers": {"X-Forwarded-For": "203.0.113.9"}}, 403, 403),
            ("through a proxy that forwards the host",
             {"headers": {"Forwarded": "for=203.0.113.9"}}, 403, 403),
            ("started by another website",
             {"headers": {"Sec-Fetch-Site": "cross-site"}}, 403, 403),
        ]
        for description, arguments, without_flag, with_flag in cases:
            with self.subTest(description):
                self.assertEqual(self.decide(remote_flag=False, **arguments), without_flag)
                self.assertEqual(self.decide(remote_flag=True, **arguments), with_flag)


class DisconnectTests(TaphookTestCase):
    def test_hanging_up_prints_no_traceback(self) -> None:
        box = self.taphook()
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            for partial in (b"", b"POST /hook HTTP/1.1\r\nHost: x\r\nContent-Length: 50\r\n\r\nab",
                            b"GET /hook HTT"):
                with socket.create_connection(("127.0.0.1", box.server_port)) as sock:
                    sock.sendall(partial)
                    # An abortive close sends a reset instead of a polite FIN.
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                    struct.pack("ii", 1, 0))
            time.sleep(0.3)
            self.assertEqual(self.call(box, "POST", "/after").status, 200)
        self.assertEqual(errors.getvalue(), "")

    def test_handle_error_hides_disconnects_but_reports_real_errors(self) -> None:
        box = self.taphook()
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            for exc in (ConnectionResetError(), BrokenPipeError(), TimeoutError()):
                try:
                    raise exc
                except OSError:
                    box.handle_error(None, ("127.0.0.1", 1))
            self.assertEqual(errors.getvalue(), "")
            try:
                raise ValueError("a genuine bug")
            except ValueError:
                box.handle_error(None, ("127.0.0.1", 1))
        self.assertIn("ValueError: a genuine bug", errors.getvalue())


class StatsTests(TaphookTestCase):
    def test_stats_and_info_endpoints(self) -> None:
        _, url = self.upstream()
        box = self.taphook(forward=url)
        self.call(box, "POST", "/a", b"12345")
        self.call(box, "POST", "/a")
        self.call(box, "GET", "/teapot")
        self.replay(box, self.listing(box)[0]["id"])

        for window in ("900", "3600", "86400", "all"):
            with self.subTest(window=window):
                response = self.call(box, "GET", f"/_taphook/api/stats?window={window}")
                stats = response.json()
                self.assertEqual((stats["total"], stats["failed"], stats["replays"]), (4, 2, 1))
                self.assertEqual(stats["success_rate"], 50.0)
                self.assertEqual(stats["bytes"], 5)
                self.assertEqual(len(stats["buckets"]), 30)
                self.assertEqual(sum(b["ok"] + b["failed"] for b in stats["buckets"]), 4)
                self.assertEqual(stats["latency"]["count"], 4)
                self.assertEqual(dict(stats["methods"]), {"GET": 2, "POST": 2})
                self.assertEqual(dict(stats["status_classes"])["4xx"], 2)
                self.assertEqual(sum(n for _, n in stats["latency_bands"]), 4)
                self.assertEqual({p["path"]: p["count"] for p in stats["paths"]},
                                 {"/a": 2, "/teapot": 2})

        self.assertEqual(self.call(box, "GET", "/_taphook/api/stats?window=7").status, 400)
        info = self.call(box, "GET", "/_taphook/api/info").json()
        self.assertEqual((info["forward"], info["max_requests"]), (url, 500))

    def test_empty_old_and_capture_only_data(self) -> None:
        empty = compute_stats([], None, 1_000_000.0)
        self.assertEqual((empty["total"], empty["success_rate"], empty["latency"]["p50"]),
                         (0, None, None))
        store = RequestStore(":memory:")
        self.addCleanup(store.close)
        store.add(RequestRecord(method="GET", path="/old",
                                timestamp="2020-01-01T00:00:00+00:00", duration_ms=9.0))
        items = store.list()
        now = 1_800_000_000.0
        self.assertEqual(compute_stats(items, 900, now)["total"], 0)
        everything = compute_stats(items, None, now)
        self.assertEqual(sum(b["ok"] for b in everything["buckets"]), 1)
        self.assertEqual(everything["latency"]["count"], 0)

    def test_percentile(self) -> None:
        self.assertEqual(percentile([4, 1, 3, 2], 0.5), 2)
        self.assertEqual(percentile(list(range(1, 101)), 0.95), 95)
        self.assertIsNone(percentile([], 0.5))


class StoreTests(TaphookTestCase):
    def test_retention_prunes_oldest(self) -> None:
        box = self.taphook(max_requests=3)
        for number in range(5):
            self.call(box, "GET", f"/{number}")
        self.assertEqual([i["path"] for i in self.listing(box)], ["/4", "/3", "/2"])

    def record(self, body: bytes = b"x", path: str = "/p") -> RequestRecord:
        return RequestRecord(method="POST", path=path, query_string="", headers=[],
                             body=body, content_type="", forward_url=None, forward_status=200,
                             forward_headers=None, forward_body=None, duration_ms=1.0)

    def test_size_limit_prunes_oldest_first(self) -> None:
        store = RequestStore(MEMORY, max_bytes=100_000)
        self.addCleanup(store.close)
        for number in range(10):  # About 27 KB each once encoded.
            store.add(self.record(bytes(20_000), f"/{number}"))
        kept = [item.path for item in store.list()]
        self.assertEqual(kept, ["/9", "/8", "/7"])  # 3 x ~27 KB fits, a 4th does not.
        # One record larger than the whole limit is still kept, alone.
        store.add(self.record(bytes(200_000), "/huge"))
        self.assertEqual([item.path for item in store.list()], ["/huge"])
        store.add(self.record(b"small", "/after"))
        self.assertEqual([item.path for item in store.list()], ["/after"])

    def test_growing_stream_counts_towards_the_limit(self) -> None:
        store = RequestStore(MEMORY, max_bytes=50_000)
        self.addCleanup(store.close)
        store.add(self.record(b"a", "/old"))
        streaming = self.record(b"b", "/stream")
        store.add(streaming)
        store.set_response(streaming.id, bytes(60_000))
        self.assertEqual([item.path for item in store.list()], ["/stream"])
        with self.assertRaises(ValueError):
            RequestStore(MEMORY, max_bytes=0)

    @unittest.skipIf(sqlite3.sqlite_version_info < (3, 35), "DROP COLUMN needs SQLite 3.35")
    def test_existing_databases_are_upgraded_with_sizes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.db"
            first = RequestStore(path)
            first.add(self.record(bytes(30_000), "/a"), self.record(bytes(30_000), "/b"))
            first.close()
            connection = sqlite3.connect(path)
            connection.execute("ALTER TABLE requests DROP COLUMN stored_bytes")
            connection.commit()
            connection.close()
            reopened = RequestStore(path, max_bytes=50_000)  # Sizes are rebuilt, then pruned.
            try:
                reopened.add(self.record(b"x", "/c"))
                self.assertEqual([item.path for item in reopened.list()], ["/c", "/b"])
            finally:
                reopened.close()  # Windows cannot delete a file that is still open.

    def test_search_is_cached_until_something_changes(self) -> None:
        store = RequestStore(MEMORY)
        self.addCleanup(store.close)
        store.add(self.record(b"needle in here", "/a"))
        with mock.patch("taphook.db.decode_body", wraps=decode_body) as spy:
            self.assertEqual(len(store.list("needle")), 1)
            self.assertEqual(len(store.list("needle")), 1)
            self.assertEqual(spy.call_count, 1)  # The second poll did no decoding.
            store.add(self.record(b"another needle", "/b"))
            self.assertEqual(len(store.list("needle")), 2)
            store.clear()
            self.assertEqual(store.list("needle"), [])

    def test_search_only_reads_the_start_of_huge_bodies(self) -> None:
        store = RequestStore(MEMORY)
        self.addCleanup(store.close)
        store.add(self.record(b"start-marker " + bytes(400_000) + b" end-marker"))
        self.assertEqual(len(store.list("start-marker")), 1)
        self.assertEqual(store.list("end-marker"), [])

    @unittest.skipIf(os.name == "nt", "Windows has no permission bits")
    def test_existing_database_files_are_made_private(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            home.chmod(0o755)
            path = home / "requests.db"
            path.touch()
            path.chmod(0o644)
            for suffix in ("-wal", "-shm"):
                sibling = home / ("requests.db" + suffix)
                sibling.touch()
                sibling.chmod(0o664)
            store = RequestStore(path)
            try:
                for name in ("requests.db", "requests.db-wal", "requests.db-shm"):
                    self.assertEqual((home / name).stat().st_mode & 0o777, 0o600, name)
                # A folder the user picked may hold other things, so it is not changed.
                self.assertEqual(home.stat().st_mode & 0o777, 0o755)
            finally:
                store.close()

    def test_concurrent_writes_and_polling(self) -> None:
        box = self.taphook()

        def work(number: int) -> int:
            if number % 4 == 0:
                return self.call(box, "GET", "/_taphook/api/requests").status
            return self.call(box, "POST", f"/{number}", b"x" * 1000).status

        with ThreadPoolExecutor(max_workers=16) as pool:
            statuses = list(pool.map(work, range(120)))
        self.assertEqual(set(statuses), {200})
        self.assertEqual(len(self.listing(box)), 90)

    def test_persists_across_reopen_in_wal_mode(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "nested" / "r.db"
            first = RequestStore(path)
            record = RequestRecord(method="GET", path="/p", body=b"\x00\xff")
            first.add(record)
            mode = first._conn.execute("PRAGMA journal_mode").fetchone()[0]
            first.close()
            second = RequestStore(path)
            loaded = second.get(record.id)
            second.close()
        self.assertEqual(mode, "wal")
        self.assertEqual(loaded, record)


class CliTests(unittest.TestCase):
    def test_defaults(self) -> None:
        args = build_parser().parse_args([])
        self.assertEqual((args.port, args.host, args.max_requests, args.timeout),
                         (4040, "127.0.0.1", 500, 10.0))

    def test_rejects_bad_arguments(self) -> None:
        for argv in (["--forward", "localhost:3000"], ["--max-requests", "0"],
                     ["--timeout", "nan"], ["--port", "abc"],
                     ["--forward", "http://localhost:4040"]):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    main(argv)

    def test_banner_is_aligned_and_logs_are_sanitised(self) -> None:
        banner = startup_banner([("A", "1"), ("Longer", "x" * 40)], unicode_ok=False)
        self.assertEqual(len({len(line) for line in banner.splitlines()}), 1)
        line = format_log_line(RequestRecord(method="GET", path="/\x1b[2J"), color=False)
        self.assertNotIn("\x1b", line)


if __name__ == "__main__":
    unittest.main()
