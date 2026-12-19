"""The HTTP server: reads requests, captures webhooks and forwards them."""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import socketserver
import sqlite3
import sys
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, BinaryIO, cast

from taphook import __version__, api
from taphook.config import (
    MAX_IMPORT_BYTES,
    MAX_REQUEST_BYTES,
    PREFIX,
    CustomReply,
    RequestError,
    ServerConfig,
    is_loopback,
)
from taphook.db import Headers, RequestRecord, RequestStore
from taphook.forwarding import (
    NETWORK_ERRORS,
    ForwardResult,
    Upstream,
    elapsed_ms,
    encode_target,
    failure,
    join_url,
    make_record,
    parse_target,
)
from taphook.headers import one_line, safe_headers
from taphook.websocket import Handshake, Transcript, is_websocket_request, relay

__all__ = ["PREFIX", "CustomReply", "ServerConfig", "TaphookServer", "is_loopback",
           "parse_target"]

MAX_STREAM_CAPTURE = 1024 * 1024
STREAM_IDLE_TIMEOUT = 300.0
# Pages opened in a browser through taphook must not share the dashboard's origin.
_SANDBOX = ("Content-Security-Policy", "sandbox allow-scripts allow-forms")
_DOCUMENTS = frozenset({"document", "iframe", "frame", "embed", "object"})


class TaphookServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR would let a second process take over the port.
    allow_reuse_address = os.name != "nt"
    request_queue_size = 128

    def __init__(self, config: ServerConfig, store: RequestStore,
                 on_record: Callable[[RequestRecord], None] | None = None) -> None:
        self.config = config
        self.store = store
        self.on_record = on_record
        self.reply: CustomReply | None = None
        self.live: set[str] = set()  # Ids of streams that are still open.
        if ":" in config.host:
            self.address_family = socket.AF_INET6
        super().__init__((config.host, config.port), TaphookHandler)

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        # HTTPServer.server_bind does a reverse DNS lookup that can stall startup.
        socketserver.TCPServer.server_bind(self)
        self.server_name = self.config.host
        self.server_port = int(self.server_address[1])

    @property
    def dashboard_url(self) -> str:
        return f"http://localhost:{self.server_port}{PREFIX}"

    def default_replay_url(self, record: RequestRecord) -> str | None:
        """Where a replay goes when the caller does not override the target."""
        if record.is_replay and record.forward_url:
            return record.forward_url
        if self.config.forward:
            return join_url(self.config.forward, record.path, record.query_string)
        return record.forward_url

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Ignore clients that hang up; report everything else."""
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)

    def save(self, record: RequestRecord) -> None:
        self.store.add(record)
        if self.on_record is not None:
            self.on_record(record)

    def update_response(self, request_id: str, body: bytes) -> None:
        try:
            self.store.set_response(request_id, body)
        except sqlite3.Error:
            pass  # The server is shutting down.


class TaphookHandler(BaseHTTPRequestHandler):
    server: TaphookServer
    protocol_version = "HTTP/1.1"
    server_version = f"taphook/{__version__}"
    timeout = 60  # Drop idle or stalled client sockets.

    def __getattr__(self, name: str) -> Callable[[], None]:
        # http.server looks up ``do_<METHOD>``; accept every method.
        if name.startswith("do_"):
            return self._dispatch
        raise AttributeError(name)

    def log_message(self, format: str, *args: Any) -> None:
        """Silence the default access log; the CLI prints its own."""

    def _dispatch(self) -> None:
        try:
            body = self._read_body()
            target = self.path
            if target.lower().startswith(("http://", "https://")):
                split = urllib.parse.urlsplit(target)
                target = (split.path or "/") + (f"?{split.query}" if split.query else "")
            raw_path, _, raw_query = target.partition("?")
            path = encode_target(raw_path, "latin-1")
            query = encode_target(raw_query, "latin-1")
            if path == PREFIX or path.startswith(PREFIX + "/"):
                api.handle(self, path[len(PREFIX):].rstrip("/"), query, body)
            else:
                self._capture(path, query, body)
        except RequestError as exc:
            self.send_json(exc.status, {"error": exc.message})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001 - keep the server alive and tell the client.
            print(f"taphook: internal error: {exc!r}", file=sys.stderr, flush=True)
            self.close_connection = True
            try:
                self.send_json(500, {"error": "internal taphook error"})
            except OSError:
                pass

    # -- reading ----------------------------------------------------------

    def _read_body(self) -> bytes:
        limit = (MAX_IMPORT_BYTES if self.path.startswith(f"{PREFIX}/api/import")
                 else MAX_REQUEST_BYTES)
        try:
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                return self._read_chunked(limit)
            lengths = set(self.headers.get_all("Content-Length") or [])
            if not lengths:
                return b""
            value = lengths.pop().strip()
            if lengths or not (value.isascii() and value.isdigit()):
                raise RequestError(400, "invalid Content-Length")
            length = int(value)
            if length > limit:
                raise RequestError(413, f"request body exceeds {limit // (1024 * 1024)} MiB")
            data = self.rfile.read(length)
            if len(data) != length:
                raise RequestError(400, "incomplete request body")
            return data
        except RequestError:
            self.close_connection = True  # Unread bytes would corrupt keep-alive.
            raise

    def _read_chunked(self, limit: int) -> bytes:
        data = bytearray()
        while True:
            line = self.rfile.readline(1024).split(b";")[0].strip()
            if not re.fullmatch(rb"[0-9A-Fa-f]{1,8}", line):
                raise RequestError(400, "invalid chunk size")
            size = int(line, 16)
            if size == 0:
                break
            if len(data) + size > limit:
                raise RequestError(413, f"request body exceeds {limit // (1024 * 1024)} MiB")
            chunk = self.rfile.read(size)
            if len(chunk) != size or self.rfile.readline(3) not in (b"\r\n", b"\n"):
                raise RequestError(400, "malformed chunk")
            data += chunk
        while self.rfile.readline(65536) not in (b"\r\n", b"\n", b""):
            pass  # Discard trailers.
        return bytes(data)

    # -- writing ----------------------------------------------------------

    def send_bytes(self, status: int, headers: Headers, body: bytes) -> None:
        """Send a complete response."""
        bodiless = status < 200 or status in (204, 304)
        is_head = self.command == "HEAD"
        self.send_response_only(status)
        names = {name.lower() for name, _ in headers}
        if "date" not in names:
            self.send_header("Date", self.date_time_string())
        for name, value in headers:
            # A HEAD response keeps the upstream's advertised length.
            if name.lower() == "content-length" and not is_head:
                continue
            self.send_header(name, one_line(value))
        if not bodiless and not (is_head and "content-length" in names):
            self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if not bodiless and not is_head:
            self.wfile.write(body)

    def send_json(self, status: int, payload: object) -> None:
        self.send_bytes(status, [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
        ], body=_json(payload))

    # -- webhook capture --------------------------------------------------

    def _capture(self, path: str, query: str, body: bytes) -> None:
        headers = [(name, " ".join(value.splitlines())) for name, value in self.headers.items()]
        forward = self.server.config.forward
        if not forward:
            self._answer_locally(path, query, headers, body)
            return
        url = join_url(forward, path, query)
        if is_websocket_request(self.command, headers):
            self._tunnel(path, query, headers, body, url)
            return
        started = time.perf_counter()
        timeout = self.server.config.timeout
        try:
            upstream = Upstream(self.command, url, headers, body, timeout)
        except NETWORK_ERRORS as exc:
            self._finish(path, query, headers, body, url, failure(exc, started, timeout))
            return
        if upstream.is_stream and self.command != "HEAD":
            self._stream(path, query, headers, body, url, upstream)
        else:
            self._finish(path, query, headers, body, url, upstream.read())

    def _sandbox(self) -> Headers:
        destination = self.headers.get("Sec-Fetch-Dest", "").lower()
        return [_SANDBOX] if destination in _DOCUMENTS else []

    def _answer_locally(self, path: str, query: str, headers: Headers, body: bytes) -> None:
        started = time.perf_counter()
        reply = self.server.reply
        record = make_record(self.command, path, query, headers, body, None, None,
                             elapsed_ms(started))
        if reply is None:
            self.server.save(record)
            self.send_json(200, {"status": "captured", "id": record.id,
                                 "dashboard": self.server.dashboard_url})
            return
        self.server.save(replace(record, forward_status=reply.status,
                                 duration_ms=round(record.duration_ms + reply.delay * 1000, 2)))
        time.sleep(reply.delay)
        self.send_bytes(reply.status, [
            ("Content-Type", reply.content_type),
            ("X-Content-Type-Options", "nosniff"),
            *self._sandbox(),
        ], reply.body.encode("utf-8", "replace"))

    def _finish(self, path: str, query: str, headers: Headers, body: bytes, url: str,
                result: ForwardResult) -> None:
        """Store a completed exchange and relay the response to the caller."""
        record = make_record(self.command, path, query, headers, body, url, result,
                             result.duration_ms)
        self.server.save(record)
        if result.status is None:
            self.send_json(result.error_status, {
                "error": "forwarding_failed",
                "message": f"taphook saved the request but could not forward it. {result.error}",
                "target": url,
                "id": record.id,
            })
        else:
            self.send_bytes(result.status, safe_headers(result.headers or []) + self._sandbox(),
                            result.body or b"")

    def _stream(self, path: str, query: str, headers: Headers, body: bytes, url: str,
                upstream: Upstream) -> None:
        """Relay a streaming response as it arrives, keeping the first 1 MiB."""
        result = ForwardResult(upstream.header_ms, status=upstream.status,
                               headers=upstream.headers, body=b"")
        record = make_record(self.command, path, query, headers, body, url, result,
                             upstream.header_ms)
        self.server.live.add(record.id)
        captured = bytearray()
        try:
            self.server.save(record)
            upstream.set_idle_timeout(STREAM_IDLE_TIMEOUT)
            chunked = self.request_version == "HTTP/1.1"
            self.close_connection = True
            self.send_response_only(upstream.status)
            for name, value in safe_headers(upstream.headers, frozenset({"content-length"})):
                self.send_header(name, one_line(value))
            for name, value in self._sandbox():
                self.send_header(name, value)
            if chunked:
                self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            saved = 0.0
            while chunk := upstream.response.read1(65536):
                self.wfile.write(b"%X\r\n%s\r\n" % (len(chunk), chunk) if chunked else chunk)
                captured += chunk[:MAX_STREAM_CAPTURE - len(captured)]
                if time.monotonic() - saved >= 0.5:
                    saved = time.monotonic()
                    self.server.update_response(record.id, bytes(captured))
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except (OSError, http.client.HTTPException):
            pass  # Either side went away; keep what was captured.
        finally:
            upstream.close()
            self.server.update_response(record.id, bytes(captured))
            self.server.live.discard(record.id)

    def _tunnel(self, path: str, query: str, headers: Headers, body: bytes, url: str) -> None:
        """Forward a WebSocket upgrade, then relay messages until it closes."""
        started = time.perf_counter()
        timeout = self.server.config.timeout
        try:
            upstream = Handshake(url, headers, timeout)
        except NETWORK_ERRORS as exc:
            self._finish(path, query, headers, body, url, failure(exc, started, timeout))
            return
        self.close_connection = True
        if upstream.status != 101:
            with upstream.socket:
                self._finish(path, query, headers, body, url, ForwardResult(
                    elapsed_ms(started), status=upstream.status, headers=upstream.headers,
                    body=upstream.error_body()))
            return
        transcript = Transcript()
        result = ForwardResult(elapsed_ms(started), status=101, headers=upstream.headers,
                               body=transcript.to_json())
        record = make_record(self.command, path, query, headers, body, url, result,
                             result.duration_ms)
        self.server.live.add(record.id)
        try:
            self.server.save(record)
            self.send_response_only(101)
            for name, value in upstream.headers:
                self.send_header(name, one_line(value))
            self.end_headers()

            def save_progress() -> None:
                if not transcript.dropped:  # Past the limit nothing new is kept.
                    self.server.update_response(record.id, transcript.to_json())

            relay(self.connection, cast(BinaryIO, self.rfile), upstream, transcript,
                  save_progress)
        finally:
            upstream.socket.close()
            self.server.update_response(record.id, transcript.to_json())
            self.server.live.discard(record.id)


def _json(payload: object) -> bytes:
    return json.dumps(payload).encode("utf-8")
