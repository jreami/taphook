"""Save captured requests to a JSON file and load them again."""

from __future__ import annotations

import base64
import binascii
import re
import urllib.parse
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from taphook.db import Headers, RequestRecord
from taphook.headers import TOKEN

FORMAT = "taphook"
VERSION = 1
REDACTED = "[redacted]"
MAX_IMPORT = 1000
# Header and query names whose values are credentials of some kind.
_SENSITIVE = re.compile(
    r"auth|cookie|token|secret|signature|hmac|passw|pwd|credential|session|jwt|bearer"
    r"|csrf|xsrf|api[-_]?key|(^|[-_])(key|sig|sid)($|[-_])",
    re.IGNORECASE)
# Values that are recognisable secrets wherever they appear in a URL path.
_SECRET_VALUE = re.compile(
    r"eyJ[\w-]+\.[\w-]+\.[\w-]*"  # JSON Web Token
    r"|(?:sk|rk|pk)_(?:live|test)_\w{8,}|whsec_\w{8,}"  # Stripe
    r"|gh[pousr]_\w{20,}|github_pat_\w{20,}"  # GitHub
    r"|xox[abprs]-[\w-]{10,}"  # Slack
    r"|AKIA[0-9A-Z]{16}")  # AWS access key id


def _redact_path(path: str) -> str:
    """Hide path segments that are credentials.

    A segment is hidden when it looks like a known secret, or when it follows a
    segment that names one, as in ``/token/<value>``. Ordinary ids are kept.
    """
    segments = path.split("/")
    hidden = False
    for index, segment in enumerate(segments):
        if hidden or _SECRET_VALUE.fullmatch(urllib.parse.unquote(segment)):
            segments[index] = REDACTED
        hidden = bool(segment) and bool(_SENSITIVE.search(urllib.parse.unquote(segment)))
    return "/".join(segments)


def _redact_query(query: str) -> str:
    parts = []
    for part in query.split("&"):
        name, equals, _ = part.partition("=")
        secret = equals and _SENSITIVE.search(urllib.parse.unquote_plus(name))
        parts.append(f"{name}={REDACTED}" if secret else part)
    return "&".join(parts)


def export_requests(records: Sequence[RequestRecord], redact: bool) -> dict[str, Any]:
    """Build the file contents.

    With ``redact``, credential-like headers, query values and path segments are
    hidden. Bodies are always included exactly as received.
    """
    return {
        "format": FORMAT,
        "version": VERSION,
        "redacted": redact,
        "requests": [
            {
                "timestamp": r.timestamp,
                "method": r.method,
                "path": _redact_path(r.path) if redact else r.path,
                "query_string": _redact_query(r.query_string) if redact else r.query_string,
                "headers": [[n, REDACTED if redact and _SENSITIVE.search(n) else v]
                            for n, v in r.headers],
                "body_base64": base64.b64encode(r.body).decode("ascii"),
                "status": r.status,
            }
            for r in records
        ],
    }


def _require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _printable_ascii(text: object, extra: str = "") -> bool:
    return isinstance(text, str) and all(32 < ord(c) < 127 and c not in extra for c in text)


def _headers(raw: object) -> Headers:
    _require(isinstance(raw, list), "headers must be a list")
    assert isinstance(raw, list)
    headers: Headers = []
    for pair in raw:
        _require(isinstance(pair, list) and len(pair) == 2
                 and all(isinstance(item, str) for item in pair), "invalid header")
        name, value = pair
        _require(TOKEN.fullmatch(name), "invalid header name")
        _require(all(c == "\t" or 32 <= ord(c) <= 255 and ord(c) != 127 for c in value),
                 "invalid header value")
        headers.append((name, value))
    return headers


def _record(item: object, prefix: str) -> RequestRecord:
    _require(isinstance(item, dict), "each request must be an object")
    assert isinstance(item, dict)
    method, path = item.get("method"), item.get("path")
    query = item.get("query_string", "")
    _require(isinstance(method, str) and TOKEN.fullmatch(method), "invalid method")
    _require(_printable_ascii(path, "?#") and str(path).startswith("/"), "invalid path")
    _require(path != prefix and not str(path).startswith(prefix + "/"), "reserved path")
    _require(_printable_ascii(query, "#"), "invalid query string")
    status = item.get("status", 200)
    _require(type(status) is int and 100 <= status <= 599, "invalid status")
    try:
        body = base64.b64decode(item.get("body_base64", ""), validate=True)
        moment = datetime.fromisoformat(item.get("timestamp", ""))
        _require(moment.tzinfo is not None, "timestamp needs a time zone")
        stamp = moment.astimezone(timezone.utc).isoformat(timespec="milliseconds")
    except (binascii.Error, TypeError, OverflowError):
        raise ValueError("invalid body or timestamp") from None
    headers = _headers(item.get("headers", []))
    # Upstream URLs are deliberately not imported: a shared file must not be
    # able to choose where a replay is sent.
    return RequestRecord(
        method=str(method), path=str(path), query_string=str(query), headers=headers,
        body=body, timestamp=stamp, forward_status=status, imported=True,
        content_type=next((v for n, v in headers if n.lower() == "content-type"), ""))


def parse_import(data: object, prefix: str) -> list[RequestRecord]:
    """Validate a whole file before anything is stored. Raises ``ValueError``."""
    _require(isinstance(data, dict) and data.get("format") == FORMAT
             and data.get("version") == VERSION, "not a taphook export file")
    assert isinstance(data, dict)
    items = data.get("requests")
    _require(isinstance(items, list) and len(items) <= MAX_IMPORT,
             f"requests must be a list of at most {MAX_IMPORT}")
    assert isinstance(items, list)
    return [_record(item, prefix) for item in items]
