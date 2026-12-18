"""End-to-end tests for streaming responses, WebSockets and extra providers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import socket
import socketserver
import struct
import threading
import time
import unittest
from typing import Any

from taphook import signing
from taphook.websocket import MAX_MESSAGE_BYTES, FrameParser, Transcript
from tests.test_taphook import TaphookTestCase

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def frame(payload: bytes, opcode: int = 1, *, masked: bool = False, final: bool = True) -> bytes:
    head = bytearray([(0x80 if final else 0) | opcode])
    flag = 0x80 if masked else 0
    if len(payload) < 126:
        head.append(flag | len(payload))
    elif len(payload) < 65536:
        head += bytes([flag | 126]) + struct.pack(">H", len(payload))
    else:
        head += bytes([flag | 127]) + struct.pack(">Q", len(payload))
    if not masked:
        return bytes(head) + payload
    mask = os.urandom(4)
    return bytes(head) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def read_frame(reader: Any) -> tuple[int, bytes]:
    first, second = reader.read(2)
    length = second & 0x7F
    if length == 126:
        length = int(struct.unpack(">H", reader.read(2))[0])
    elif length == 127:
        length = int(struct.unpack(">Q", reader.read(8))[0])
    mask = reader.read(4) if second & 0x80 else b""
    data = reader.read(length)
    if mask:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return first & 0x0F, data


class RawHandler(socketserver.StreamRequestHandler):
    """An upstream that serves a slow event stream or a WebSocket echo."""

    server: RawServer

    def handle(self) -> None:
        request_line = self.rfile.readline().decode()
        headers = http.client.parse_headers(self.rfile)
        self.server.headers = dict(headers.items())
        if "/events" in request_line:
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                             b"Transfer-Encoding: chunked\r\n\r\n")
            self.chunk(b"data: one\n\n")
            self.server.release.wait(10)
            self.chunk(b"data: two\n\n")
            self.wfile.write(b"0\r\n\r\n")
        elif "/refuse" in request_line:
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 4\r\n\r\nnope")
        else:
            key = headers["Sec-WebSocket-Key"]
            accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            # The greeting shares a packet with the handshake on purpose.
            self.wfile.write(
                (f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                 f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").encode()
                + frame(b"welcome"))
            while True:
                try:
                    opcode, data = read_frame(self.rfile)
                except (ValueError, OSError):
                    return
                self.wfile.write(frame(data, opcode))
                if opcode == 8:
                    return

    def chunk(self, data: bytes) -> None:
        self.wfile.write(b"%X\r\n%s\r\n" % (len(data), data))


class RawServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # Clients that hang up early are part of these tests.

    def __init__(self) -> None:
        self.headers: dict[str, str] = {}
        self.release = threading.Event()
        super().__init__(("127.0.0.1", 0), RawHandler)


class RawCase(TaphookTestCase):
    def raw_upstream(self) -> tuple[RawServer, str]:
        server = RawServer()
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.release.set)
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def settled(self, box: Any, request_id: str) -> dict[str, Any]:
        for _ in range(200):
            detail = self.detail(box, request_id)
            if not detail["live"]:
                return detail
            time.sleep(0.02)
        self.fail("the connection never closed")


class StreamTests(RawCase):
    def test_events_are_relayed_as_they_arrive(self) -> None:
        upstream, url = self.raw_upstream()
        box = self.taphook(url)
        connection = http.client.HTTPConnection("127.0.0.1", box.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", "/events")
        response = connection.getresponse()
        self.assertEqual(response.headers["Content-Type"], "text/event-stream")
        self.assertEqual(response.read1(100), b"data: one\n\n")  # Before the stream ends.
        item = self.listing(box)[0]
        self.assertTrue(self.detail(box, item["id"])["live"])
        upstream.release.set()
        self.assertEqual(response.read(), b"data: two\n\n")
        detail = self.settled(box, item["id"])
        self.assertEqual(detail["upstream"]["body"]["text"], "data: one\n\ndata: two\n\n")

    def test_replaying_an_endless_stream_stops_at_the_timeout(self) -> None:
        upstream, url = self.raw_upstream()
        box = self.taphook(timeout=0.5)
        self.call(box, "GET", "/events")
        started = time.monotonic()
        result = self.replay(box, self.listing(box)[0]["id"], {"target_url": url + "/events"})
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(result.status, 200)
        self.assertEqual(result.json()["request"]["upstream"]["body"]["text"], "data: one\n\n")


class WebSocketTests(RawCase):
    def connect(self, port: int, path: str = "/socket") -> tuple[socket.socket, Any, int]:
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.addCleanup(sock.close)
        sock.sendall((f"GET {path} HTTP/1.1\r\nHost: localhost:{port}\r\n"
                      "Connection: Upgrade\r\nUpgrade: websocket\r\n"
                      "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                      "Sec-WebSocket-Version: 13\r\n"
                      "Sec-WebSocket-Extensions: permessage-deflate\r\n\r\n").encode())
        reader = sock.makefile("rb")
        self.addCleanup(reader.close)
        status = int(reader.readline().split()[1])
        http.client.parse_headers(reader)
        return sock, reader, status

    def test_messages_pass_both_ways_and_are_recorded(self) -> None:
        upstream, url = self.raw_upstream()
        box = self.taphook(url)
        sock, reader, status = self.connect(box.server_port)
        self.assertEqual(status, 101)
        self.assertNotIn("Sec-WebSocket-Extensions", upstream.headers)
        self.assertEqual(read_frame(reader), (1, b"welcome"))
        big = os.urandom(100_000)
        sock.sendall(frame(b"hello", masked=True) + frame(big, 2, masked=True))
        self.assertEqual(read_frame(reader), (1, b"hello"))
        self.assertEqual(read_frame(reader), (2, big))
        item = self.listing(box)[0]
        live = self.detail(box, item["id"])
        self.assertTrue(live["live"] and live["websocket"])
        sock.sendall(frame(struct.pack(">H", 1000) + b"bye", 8, masked=True))
        self.assertEqual(read_frame(reader)[0], 8)
        detail = self.settled(box, item["id"])
        log = detail["upstream"]["websocket"]["messages"]
        sent = [m for m in log if m["from"] == "client"]
        self.assertEqual([m["type"] for m in sent], ["text", "binary", "close"])
        self.assertEqual(sent[0]["data"], "hello")
        self.assertEqual((sent[1]["size"], sent[1]["truncated"]), (100_000, True))
        self.assertEqual(base64.b64decode(sent[1]["data"]), big[:MAX_MESSAGE_BYTES])
        self.assertIn("welcome", [m["data"] for m in log if m["from"] == "server"])
        self.assertEqual(detail["status"], 101)
        refused = self.replay(box, item["id"])
        self.assertEqual(refused.status, 400)

    def test_refused_upgrade_is_passed_back(self) -> None:
        _, url = self.raw_upstream()
        box = self.taphook(url)
        _, reader, status = self.connect(box.server_port, "/refuse")
        self.assertEqual(status, 403)
        self.assertEqual(reader.read(4), b"nope")
        self.assertEqual(self.listing(box)[0]["status"], 403)

    def test_unreachable_app_gives_502(self) -> None:
        box = self.taphook("http://127.0.0.1:1")
        self.assertEqual(self.connect(box.server_port)[2], 502)

    def test_the_dashboard_is_never_tunnelled(self) -> None:
        upstream, url = self.raw_upstream()
        box = self.taphook(url)
        self.assertEqual(self.connect(box.server_port, "/_taphook/api/requests")[2], 200)
        self.assertEqual(upstream.headers, {})


class FrameParserTests(unittest.TestCase):
    def test_fragments_split_across_reads_with_a_ping_between(self) -> None:
        transcript = Transcript()
        parser = FrameParser("client", transcript)
        data = (frame(b"Hel", masked=True, final=False) + frame(b"?", 9, masked=True)
                + frame(b"lo" * 200, 0, masked=True))
        for index in range(len(data)):
            parser.feed(data[index:index + 1])
        messages = json.loads(transcript.to_json())["messages"]
        self.assertEqual([m["data"] for m in messages], ["Hel" + "lo" * 200])


class ExtraProviderTests(unittest.TestCase):
    BODY = b'{"ok":true}'

    def mac(self, message: bytes, secret: str = "s3cret") -> str:
        return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()

    def signed(self, provider: str, headers: list[tuple[str, str]] | None = None) -> dict[str, str]:
        return dict(signing.sign(provider, headers or [], self.BODY, "s3cret", 99))

    def test_formats(self) -> None:
        body = self.BODY
        self.assertEqual(self.signed("paddle")["Paddle-Signature"],
                         "ts=99;h1=" + self.mac(b"99:" + body))
        self.assertEqual(self.signed("linear")["Linear-Signature"], self.mac(body))
        self.assertEqual(self.signed("dropbox")["X-Dropbox-Signature"], self.mac(body))
        zoom = self.signed("zoom")
        self.assertEqual(zoom["X-Zm-Signature"], "v0=" + self.mac(b"v0:99:" + body))
        self.assertEqual(zoom["X-Zm-Request-Timestamp"], "99")
        typeform = self.signed("typeform")["Typeform-Signature"].removeprefix("sha256=")
        self.assertEqual(base64.b64decode(typeform).hex(), self.mac(body))

    def test_standard_webhooks_published_example(self) -> None:
        # The public example key and result from the scheme's documentation.
        # Not a real secret; it is split only so secret scanners do not flag it.
        signed = dict(signing.sign(
            "standard", [("svix-id", "msg_p5jXN8AQM9LWM0D4loKWxJek"), ("svix-signature", "v1,x")],
            b'{"test": 2432232314}', "whsec_" + "MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw", 1614265330))
        self.assertEqual(signed["svix-signature"],
                         "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=")
        self.assertEqual(signed["svix-timestamp"], "1614265330")

    def test_standard_webhooks_rejects_a_bad_secret(self) -> None:
        with self.assertRaises(ValueError):
            signing.sign("standard", [], self.BODY, "not base64!", 0)

    def test_detection(self) -> None:
        for key, provider in signing.PROVIDERS.items():
            for marker in provider.markers:
                self.assertEqual(signing.detect([(marker.upper(), "x")]), key)


if __name__ == "__main__":
    unittest.main()
