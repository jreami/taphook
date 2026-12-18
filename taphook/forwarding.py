"""Send requests to the upstream application.

``http.client`` is used because it keeps header casing and duplicates, never
follows redirects, and ignores proxy environment variables.
"""

from __future__ import annotations

import http.client
import socket
import time
import urllib.parse
from dataclasses import dataclass

from taphook.config import MAX_RESPONSE_BYTES
from taphook.db import Headers, RequestRecord, error_payload
from taphook.headers import header_value, safe_headers

# Recomputed for every outgoing request.
_REQUEST_ONLY = frozenset({"host", "content-length", "expect"})
_STREAM_TYPES = frozenset({
    "text/event-stream", "application/x-ndjson", "application/jsonl",
    "application/stream+json",
})
NETWORK_ERRORS = (OSError, http.client.HTTPException, ValueError)


@dataclass(frozen=True)
class ForwardResult:
    """Outcome of one upstream exchange: a response or an error."""

    duration_ms: float
    status: int | None = None
    headers: Headers | None = None
    body: bytes | None = None
    error: str | None = None
    error_status: int = 502


def elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


def failure(exc: Exception, started: float, timeout: float) -> ForwardResult:
    """Describe a network error. Timeouts map to 504, everything else to 502."""
    if isinstance(exc, TimeoutError):
        return ForwardResult(elapsed_ms(started), error=f"Upstream timed out after {timeout:g}s",
                             error_status=504)
    return ForwardResult(elapsed_ms(started), error=f"{type(exc).__name__}: {exc}")


def encode_target(text: str, encoding: str = "utf-8") -> str:
    """Percent-encode anything that cannot appear in an HTTP request line."""
    return "".join(
        char if 32 < ord(char) < 127
        else urllib.parse.quote(char, safe="", encoding=encoding, errors="replace")
        for char in text
    )


def parse_target(url: str) -> urllib.parse.SplitResult:
    """Validate an absolute http(s) URL, raising ``ValueError`` if unusable."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"not an absolute http(s) URL: {url!r}")
    if parts.username is not None:
        raise ValueError("credentials in the URL are not supported; use a header")
    _ = parts.port  # Raises ValueError for a malformed port.
    return parts


def request_target(parts: urllib.parse.SplitResult) -> str:
    """The path and query to put on the request line."""
    query = f"?{parts.query}" if parts.query else ""
    return encode_target((parts.path or "/") + query)


def join_url(base: str, path: str, query: str) -> str:
    """Append a captured path and query to the forward target."""
    parts = urllib.parse.urlsplit(base)
    full_path = parts.path.rstrip("/") + "/" + path.lstrip("/")
    full_query = "&".join(item for item in (parts.query, query) if item)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, full_path, full_query, ""))


class Upstream:
    """An upstream exchange whose response body has not been read yet."""

    def __init__(self, method: str, url: str, headers: Headers, body: bytes,
                 timeout: float) -> None:
        self.started = time.perf_counter()
        self.timeout = timeout
        parts = parse_target(url)
        factory = (http.client.HTTPSConnection if parts.scheme == "https"
                   else http.client.HTTPConnection)
        self._connection = factory(parts.hostname or "", parts.port, timeout=timeout)
        try:
            self._connection.putrequest(method, request_target(parts),
                                        skip_host=True, skip_accept_encoding=True)
            self._connection.putheader("Host", parts.netloc)
            for name, value in safe_headers(headers, _REQUEST_ONLY):
                self._connection.putheader(name, value)
            if body or method in ("POST", "PUT", "PATCH"):
                self._connection.putheader("Content-Length", str(len(body)))
            self._connection.endheaders(body or None)
            self._socket: socket.socket | None = self._connection.sock
            self.response = self._connection.getresponse()
        except BaseException:
            self._connection.close()
            raise
        self.status = self.response.status
        self.headers: Headers = list(self.response.headers.items())
        self.header_ms = elapsed_ms(self.started)

    @property
    def is_stream(self) -> bool:
        """True for responses that are meant to arrive piece by piece."""
        content_type = header_value(self.headers, "content-type").split(";")[0]
        return content_type.strip().lower() in _STREAM_TYPES

    def set_idle_timeout(self, seconds: float) -> None:
        if self._socket is not None and self._socket.fileno() != -1:
            self._socket.settimeout(seconds)

    def read(self) -> ForwardResult:
        """Read the whole body.

        A stream may never end, so it is collected for at most ``timeout``
        seconds and whatever arrived is returned.
        """
        try:
            if self.is_stream:
                data = self._read_stream()
            else:
                data = self.response.read(MAX_RESPONSE_BYTES + 1)
        except NETWORK_ERRORS as exc:
            return failure(exc, self.started, self.timeout)
        finally:
            self.close()
        if len(data) > MAX_RESPONSE_BYTES:
            return ForwardResult(elapsed_ms(self.started), error="Upstream response exceeds 50 MiB")
        return ForwardResult(elapsed_ms(self.started), status=self.status,
                             headers=self.headers, body=data)

    def _read_stream(self) -> bytes:
        data = bytearray()
        deadline = self.started + self.timeout
        try:
            while time.perf_counter() < deadline and len(data) <= MAX_RESPONSE_BYTES:
                chunk = self.response.read1(65536)
                if not chunk:
                    break
                data += chunk
        except TimeoutError:
            pass  # A quiet stream is normal.
        return bytes(data)

    def close(self) -> None:
        self.response.close()
        self._connection.close()


def send_upstream(method: str, url: str, headers: Headers, body: bytes,
                  timeout: float) -> ForwardResult:
    """Send one request and collect the outcome. Never raises for network errors."""
    started = time.perf_counter()
    try:
        upstream = Upstream(method, url, headers, body, timeout)
    except NETWORK_ERRORS as exc:
        return failure(exc, started, timeout)
    return upstream.read()


def make_record(method: str, path: str, query: str, headers: Headers, body: bytes,
                url: str | None, result: ForwardResult | None, duration_ms: float,
                is_replay: bool = False) -> RequestRecord:
    """Combine a request and its forwarding outcome into one stored record."""
    stored_body = None if result is None else result.body
    if result is not None and result.error is not None:
        stored_body = error_payload(result.error_status, result.error)
    return RequestRecord(
        method=method,
        path=path,
        query_string=query,
        headers=headers,
        body=body,
        content_type=header_value(headers, "content-type"),
        forward_url=url,
        forward_status=None if result is None else result.status,
        forward_headers=None if result is None else result.headers,
        forward_body=stored_body,
        duration_ms=duration_ms,
        is_replay=is_replay,
    )
