"""Relay WebSocket connections and keep a transcript of their messages."""

from __future__ import annotations

import base64
import http.client
import json
import selectors
import socket
import ssl
import threading
import time
from collections.abc import Callable
from typing import Any, BinaryIO

from taphook.db import Headers
from taphook.forwarding import parse_target, request_target
from taphook.headers import header_tokens, header_value, safe_headers

MAX_MESSAGES = 200
MAX_MESSAGE_BYTES = 16 * 1024
SEND_TIMEOUT = 60.0
_TEXT, _BINARY, _CLOSE, _CONTINUATION = 0x1, 0x2, 0x8, 0x0


def is_websocket_request(method: str, headers: Headers) -> bool:
    return (method == "GET"
            and "upgrade" in header_tokens(headers, "connection")
            and header_value(headers, "upgrade").strip().lower() == "websocket")


class Handshake:
    """Open the upstream connection and read its answer to the upgrade."""

    def __init__(self, url: str, headers: Headers, timeout: float) -> None:
        parts = parse_target(url)
        secure = parts.scheme == "https"
        address = (parts.hostname or "", parts.port or (443 if secure else 80))
        self.socket = socket.create_connection(address, timeout=timeout)
        try:
            if secure:
                context = ssl.create_default_context()
                self.socket = context.wrap_socket(self.socket, server_hostname=address[0])
            # Compression is declined so messages stay readable.
            forwarded = safe_headers(headers, frozenset({
                "host", "content-length", "sec-websocket-extensions"}))
            lines = [f"GET {request_target(parts)} HTTP/1.1", f"Host: {parts.netloc}",
                     "Connection: Upgrade", "Upgrade: websocket",
                     *(f"{name}: {value}" for name, value in forwarded)]
            self.socket.sendall("\r\n".join([*lines, "", ""]).encode("latin-1"))
            self.reader: BinaryIO = self.socket.makefile("rb")
            status_line = self.reader.readline(65537).split(None, 2)
            if len(status_line) < 2 or not status_line[0].startswith(b"HTTP/"):
                raise http.client.BadStatusLine("invalid handshake response")
            self.status = int(status_line[1])
            self.headers: Headers = list(http.client.parse_headers(self.reader).items())
        except BaseException:
            self.socket.close()
            raise

    def error_body(self) -> bytes:
        """Body of a refused upgrade, limited in size."""
        length = header_value(self.headers, "content-length")
        if not length.isdigit():
            return b""
        return self.reader.read(min(int(length), 1024 * 1024))


class Transcript:
    """Messages seen in both directions, limited so memory stays bounded."""

    def __init__(self) -> None:
        self._started = time.perf_counter()
        self._lock = threading.Lock()
        self._messages: list[dict[str, Any]] = []
        self.dropped = 0

    def add(self, sender: str, opcode: int, data: bytes, size: int) -> None:
        if opcode == _TEXT:
            kind, content = "text", data.decode("utf-8", "replace")
        elif opcode == _BINARY:
            kind, content = "binary", base64.b64encode(data).decode("ascii")
        else:
            kind, content = "close", data[2:].decode("utf-8", "replace")
        with self._lock:
            if len(self._messages) >= MAX_MESSAGES:
                self.dropped += 1
                return
            self._messages.append({
                "from": sender, "type": kind, "data": content, "size": size,
                "truncated": size > len(data),
                "at_ms": round((time.perf_counter() - self._started) * 1000),
            })

    def to_json(self) -> bytes:
        with self._lock:
            return json.dumps({"messages": self._messages, "dropped": self.dropped}).encode("utf-8")


class FrameParser:
    """Incrementally read WebSocket frames (RFC 6455) without altering them."""

    def __init__(self, sender: str, transcript: Transcript) -> None:
        self._sender = sender
        self._transcript = transcript
        self._buffer = bytearray()
        self._message = bytearray()
        self._opcode = _TEXT
        self._size = 0
        # State of the frame whose payload is being consumed.
        self._remaining = 0
        self._mask = b""
        self._offset = 0
        self._final = True
        self._control: int | None = None
        self._in_frame = False

    def feed(self, data: bytes) -> bool:
        """Consume bytes. Returns True if a message was completed."""
        self._buffer += data
        completed = False
        while True:
            if not self._in_frame and not self._read_header():
                return completed
            completed = self._read_payload() or completed
            if self._in_frame:
                return completed

    def _read_header(self) -> bool:
        buffer = self._buffer
        if len(buffer) < 2:
            return False
        final, opcode = bool(buffer[0] & 0x80), buffer[0] & 0x0F
        masked, length = bool(buffer[1] & 0x80), buffer[1] & 0x7F
        position = 2
        if length >= 126:
            width = 2 if length == 126 else 8
            if len(buffer) < position + width:
                return False
            length = int.from_bytes(buffer[position:position + width], "big")
            position += width
        mask = b""
        if masked:
            if len(buffer) < position + 4:
                return False
            mask = bytes(buffer[position:position + 4])
            position += 4
        del buffer[:position]
        self._remaining, self._mask, self._offset = length, mask, 0
        self._final, self._in_frame = final, True
        if opcode >= 0x8:  # Control frames may interrupt a fragmented message.
            self._control = opcode
        else:
            self._control = None
            if opcode != _CONTINUATION:
                self._opcode, self._size = opcode, 0
                self._message.clear()
        return True

    def _read_payload(self) -> bool:
        take = min(self._remaining, len(self._buffer))
        room = MAX_MESSAGE_BYTES - (0 if self._control else len(self._message))
        kept = bytearray(self._buffer[:min(take, max(room, 0))])
        if self._mask:
            for index in range(len(kept)):
                kept[index] ^= self._mask[(self._offset + index) % 4]
        del self._buffer[:take]
        self._offset += take
        self._remaining -= take
        if self._control is None:
            self._message += kept
            self._size += take
        if self._remaining:
            return False
        self._in_frame = False
        if self._control == _CLOSE:
            self._transcript.add(self._sender, _CLOSE, bytes(kept), len(kept))
            return True
        if self._control is None and self._final:
            self._transcript.add(self._sender, self._opcode, bytes(self._message), self._size)
            self._message.clear()
            self._size = 0
            return True
        return False


def relay(client: socket.socket, client_reader: BinaryIO, upstream: Handshake,
          transcript: Transcript, on_message: Callable[[], None]) -> None:
    """Copy bytes both ways until either side closes. Blocks until then.

    One thread serves both directions: a TLS socket must not be read and
    written from two threads at once.
    """
    sockets = {"client": client, "server": upstream.socket}
    parsers = {sender: FrameParser(sender, transcript) for sender in sockets}
    peers = {"client": upstream.socket, "server": client}

    def pass_on(sender: str, chunk: bytes) -> None:
        peers[sender].sendall(chunk)
        if parsers[sender].feed(chunk):
            on_message()

    try:
        # Frames that arrived with the handshake are already in the readers.
        for sender, reader in (("client", client_reader), ("server", upstream.reader)):
            sockets[sender].setblocking(False)
            try:
                buffered = reader.read1(65536)  # type: ignore[attr-defined]
            except OSError:
                buffered = b""
            sockets[sender].settimeout(SEND_TIMEOUT)
            if buffered:
                pass_on(sender, buffered)
        with selectors.DefaultSelector() as selector:
            for sender, sock in sockets.items():
                selector.register(sock, selectors.EVENT_READ, sender)
            while True:
                # TLS may hold decrypted bytes the selector cannot see.
                ready = [sender for sender, sock in sockets.items()
                         if isinstance(sock, ssl.SSLSocket) and sock.pending()]
                for sender in ready or [key.data for key, _ in selector.select()]:
                    chunk = sockets[sender].recv(65536)
                    if not chunk:
                        return
                    pass_on(sender, chunk)
    except (OSError, ValueError):
        pass  # A dropped connection simply ends the session.
    finally:
        upstream.socket.close()
