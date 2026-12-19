"""Thread-safe SQLite persistence for captured requests."""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from taphook.compression import decode_body

Headers = list[tuple[str, str]]

DEFAULT_DB_PATH = Path("~/.taphook/requests.db")
MEMORY = ":memory:"
DEFAULT_MAX_BYTES = 512 * 1024 * 1024
# Search reads this much of each body, so a poll never decodes huge captures.
SEARCH_BYTES = 256 * 1024
_SEARCH_B64 = (SEARCH_BYTES + 2) // 3 * 4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    seq                  INTEGER PRIMARY KEY AUTOINCREMENT,
    id                   TEXT NOT NULL UNIQUE,
    timestamp            TEXT NOT NULL,
    method               TEXT NOT NULL,
    path                 TEXT NOT NULL,
    query_string         TEXT NOT NULL,
    headers_json         TEXT NOT NULL,
    body_b64             TEXT NOT NULL,
    content_type         TEXT NOT NULL,
    forward_url          TEXT,
    forward_status       INTEGER,
    forward_headers_json TEXT,
    forward_body_b64     TEXT,
    duration_ms          REAL NOT NULL,
    is_replay            INTEGER NOT NULL CHECK (is_replay IN (0, 1)),
    is_imported          INTEGER NOT NULL DEFAULT 0,
    stored_bytes         INTEGER NOT NULL DEFAULT 0
)
"""


def _tighten(database: Path) -> None:
    """Make an existing database private, where the system has permission bits.

    Only taphook's own files are changed, plus its default folder. A folder the
    user chose is left alone, because it may hold other things.
    """
    if os.name == "nt":
        return
    targets = [(database, 0o600)]
    targets += [(database.with_name(database.name + suffix), 0o600) for suffix in ("-wal", "-shm")]
    if database.parent == DEFAULT_DB_PATH.expanduser().parent:
        targets.append((database.parent, 0o700))
    for target, mode in targets:
        try:
            if target.exists() and target.stat().st_mode & 0o077:
                target.chmod(mode)
        except OSError:
            pass  # Not the owner, or a read-only file system. Opening may still work.


def new_id() -> str:
    """Return a fresh UUID4 string."""
    return str(uuid.uuid4())


def utc_now() -> str:
    """Return the current time as an ISO-8601 UTC string."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _decode_headers(raw: str) -> Headers:
    return [(str(name), str(value)) for name, value in json.loads(raw)]


def error_payload(status: int, message: str) -> bytes:
    """Serialise a forwarding failure for the ``forward_body_b64`` column."""
    return json.dumps({"status": status, "message": message}).encode("utf-8")


def _effective_status(
    forward_url: str | None, forward_status: int | None, failure: bytes | None
) -> int:
    """The status code the caller of taphook received."""
    if forward_status is not None:
        return forward_status
    if forward_url is None:
        return 200
    try:
        return int(json.loads(failure or b"")["status"])
    except (ValueError, KeyError, TypeError):
        return 502


@dataclass(frozen=True)
class RequestRecord:
    """One captured (or replayed or imported) request plus its outcome.

    When forwarding fails, ``forward_url`` is set, ``forward_status`` is
    ``None`` and ``forward_body`` holds an :func:`error_payload`. Without a
    ``forward_url``, ``forward_status`` is a custom or imported status.
    """

    method: str
    path: str
    query_string: str = ""
    headers: Headers = field(default_factory=list)
    body: bytes = b""
    content_type: str = ""
    forward_url: str | None = None
    forward_status: int | None = None
    forward_headers: Headers | None = None
    forward_body: bytes | None = None
    duration_ms: float = 0.0
    is_replay: bool = False
    imported: bool = False
    id: str = field(default_factory=new_id)
    timestamp: str = field(default_factory=utc_now)

    @property
    def status(self) -> int:
        return _effective_status(self.forward_url, self.forward_status, self.forward_body)

    @property
    def forward_error(self) -> str | None:
        if self.forward_url is None or self.forward_status is not None:
            return None
        try:
            return str(json.loads(self.forward_body or b"")["message"])
        except (ValueError, KeyError, TypeError):
            return "Forwarding failed"


@dataclass(frozen=True)
class RequestSummary:
    """Lightweight row used by the list view."""

    seq: int
    id: str
    timestamp: str
    method: str
    path: str
    query_string: str
    content_type: str
    status: int
    forward_status: int | None
    duration_ms: float
    is_replay: bool
    imported: bool
    size: int


class RequestStore:
    """SQLite store that is safe to share between server threads.

    A single connection is guarded by a lock, so writers and dashboard polling
    are serialised inside the process.
    """

    def __init__(self, path: str | os.PathLike[str] = DEFAULT_DB_PATH,
                 max_requests: int = 500, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be at least 1")
        if max_bytes < 1:
            raise ValueError("max_bytes must be at least 1")
        self.max_requests = max_requests
        self.max_bytes = max_bytes
        self._version = 0  # Bumped by every change, to expire cached searches.
        self._search_cache: tuple[tuple[int, str, str], list[RequestSummary]] | None = None
        self.path = self._prepare(path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute(_SCHEMA)
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(requests)")}
            if "is_imported" not in columns:  # Databases from earlier versions.
                self._conn.execute(
                    "ALTER TABLE requests ADD COLUMN is_imported INTEGER NOT NULL DEFAULT 0")
            if "stored_bytes" not in columns:
                self._conn.execute(
                    "ALTER TABLE requests ADD COLUMN stored_bytes INTEGER NOT NULL DEFAULT 0")
                self._conn.execute(
                    "UPDATE requests SET stored_bytes = length(headers_json) + length(body_b64)"
                    " + IFNULL(length(forward_headers_json), 0)"
                    " + IFNULL(length(forward_body_b64), 0)")
            self._prune()

    @staticmethod
    def _prepare(path: str | os.PathLike[str]) -> str:
        """Create the database file, readable only by its owner."""
        if os.fspath(path) == MEMORY:
            return MEMORY
        resolved = Path(path).expanduser()
        resolved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not resolved.exists():
            # Captured headers often contain credentials.
            os.close(os.open(resolved, os.O_CREAT | os.O_WRONLY, 0o600))
        else:
            _tighten(resolved)
        return str(resolved)

    def _prune(self) -> None:
        """Drop the oldest records beyond the count limit or the size limit.

        The newest record is always kept, even if it alone exceeds the size
        limit, so a single large capture is never lost the moment it arrives.
        """
        self._version += 1
        self._conn.execute(
            "DELETE FROM requests WHERE seq NOT IN "
            "(SELECT seq FROM requests ORDER BY seq DESC LIMIT ?)",
            (self.max_requests,),
        )
        total = 0
        for position, (seq, size) in enumerate(self._conn.execute(
                "SELECT seq, stored_bytes FROM requests ORDER BY seq DESC").fetchall()):
            total += size
            if total > self.max_bytes and position > 0:
                self._conn.execute("DELETE FROM requests WHERE seq <= ?", (seq,))
                break

    def add(self, *records: RequestRecord) -> None:
        """Insert records in one transaction and enforce the retention limit."""
        with self._lock, self._conn:
            for record in records:
                self._insert(record)
            self._prune()

    def _insert(self, record: RequestRecord) -> None:
        headers_json = json.dumps(record.headers)
        body_b64 = _encode(record.body)
        forward_headers_json = (None if record.forward_headers is None
                                else json.dumps(record.forward_headers))
        forward_body_b64 = None if record.forward_body is None else _encode(record.forward_body)
        stored = (len(headers_json) + len(body_b64) + len(forward_headers_json or "")
                  + len(forward_body_b64 or ""))
        values = (
            record.id,
            record.timestamp,
            record.method,
            record.path,
            record.query_string,
            headers_json,
            body_b64,
            record.content_type,
            record.forward_url,
            record.forward_status,
            forward_headers_json,
            forward_body_b64,
            record.duration_ms,
            int(record.is_replay),
            int(record.imported),
            stored,
        )
        self._conn.execute(
            "INSERT INTO requests (id, timestamp, method, path, query_string, "
            "headers_json, body_b64, content_type, forward_url, forward_status, "
            "forward_headers_json, forward_body_b64, duration_ms, is_replay, is_imported, "
            "stored_bytes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )

    def set_response(self, request_id: str, body: bytes) -> None:
        """Update the captured response of a stream that is still running."""
        with self._lock, self._conn:
            encoded = _encode(body)
            self._conn.execute(
                "UPDATE requests SET forward_body_b64 = ?, stored_bytes = stored_bytes"
                " - IFNULL(length(forward_body_b64), 0) + ? WHERE id = ?",
                (encoded, len(encoded), request_id))
            self._prune()

    def get(self, request_id: str) -> RequestRecord | None:
        """Return one record, or ``None`` if it does not exist."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM requests WHERE id = ?", (request_id,)
            ).fetchone()
        if row is None:
            return None
        headers = row["forward_headers_json"]
        body = row["forward_body_b64"]
        return RequestRecord(
            id=row["id"],
            timestamp=row["timestamp"],
            method=row["method"],
            path=row["path"],
            query_string=row["query_string"],
            headers=_decode_headers(row["headers_json"]),
            body=base64.b64decode(row["body_b64"]),
            content_type=row["content_type"],
            forward_url=row["forward_url"],
            forward_status=row["forward_status"],
            forward_headers=None if headers is None else _decode_headers(headers),
            forward_body=None if body is None else base64.b64decode(body),
            duration_ms=row["duration_ms"],
            is_replay=bool(row["is_replay"]),
            imported=bool(row["is_imported"]),
        )

    def list(self, query: str = "", method: str = "") -> list[RequestSummary]:
        """Return summaries, newest first.

        ``query`` is a case-insensitive substring matched against method, path,
        query string and the decoded body. ``method`` is an exact match.
        """
        needle = query.casefold()
        key = (self._version, needle, method)
        cached = self._search_cache
        if needle and cached is not None and cached[0] == key:
            return list(cached[1])
        body_column = f"substr(body_b64, 1, {_SEARCH_B64})" if needle else "NULL"
        headers_column = "headers_json" if needle else "NULL"
        sql = (
            "SELECT seq, id, timestamp, method, path, query_string, content_type, "
            "forward_url, forward_status, duration_ms, is_replay, is_imported, "
            "(length(body_b64) / 4) * 3 - "
            "(length(body_b64) - length(rtrim(body_b64, '='))) AS size, "
            "CASE WHEN forward_status IS NULL THEN forward_body_b64 END AS failure, "
            f"{body_column} AS body, {headers_column} AS headers FROM requests"
        )
        params: tuple[str, ...] = ()
        if method:
            sql += " WHERE method = ?"
            params = (method.upper(),)
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY seq DESC", params).fetchall()

        results: list[RequestSummary] = []
        for row in rows:
            if needle:
                raw = base64.b64decode(row["body"])
                decoded = decode_body(_decode_headers(row["headers"]), raw)
                text = (decoded[1] if decoded else raw).decode("utf-8", "replace")
                haystack = (row["method"], row["path"], row["query_string"], text)
                if not any(needle in part.casefold() for part in haystack):
                    continue
            failure = None if row["failure"] is None else base64.b64decode(row["failure"])
            results.append(RequestSummary(
                seq=row["seq"],
                id=row["id"],
                timestamp=row["timestamp"],
                method=row["method"],
                path=row["path"],
                query_string=row["query_string"],
                content_type=row["content_type"],
                status=_effective_status(row["forward_url"], row["forward_status"], failure),
                # Only upstream responses count towards latency figures.
                forward_status=row["forward_status"] if row["forward_url"] else None,
                duration_ms=row["duration_ms"],
                is_replay=bool(row["is_replay"]),
                imported=bool(row["is_imported"]),
                size=row["size"],
            ))
        if needle:
            self._search_cache = (key, results)
        return list(results)

    def clear(self) -> int:
        """Delete everything and return the number of rows removed."""
        with self._lock, self._conn:
            self._version += 1
            return self._conn.execute("DELETE FROM requests").rowcount

    def close(self) -> None:
        with self._lock:
            self._conn.close()
