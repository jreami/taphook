"""Turn stored records into the JSON shown by the dashboard."""

from __future__ import annotations

import base64
import json
import urllib.parse
from typing import Any

from taphook import signing
from taphook.compression import decode_body
from taphook.config import is_loopback
from taphook.db import Headers, RequestRecord
from taphook.websocket import is_websocket_request


def _as_text(data: bytes) -> str | None:
    """Decode as UTF-8, or ``None`` when the bytes look binary."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\x00" in text else text


def body_view(body: bytes, headers: Headers) -> dict[str, Any]:
    """JSON-friendly view of raw bytes: text when valid UTF-8, plus base64.

    Compressed text bodies also get a ``decoded`` entry for display.
    """
    text = _as_text(body)
    decoded = None
    unpacked = decode_body(headers, body)
    if unpacked is not None:
        inner = _as_text(unpacked[1])
        if inner is not None:
            decoded = {"encoding": unpacked[0], "text": inner, "size": len(unpacked[1])}
    return {
        "text": text,
        "base64": base64.b64encode(body).decode("ascii"),
        "size": len(body),
        "is_binary": text is None,
        "decoded": decoded,
    }


def _upstream_view(record: RequestRecord) -> dict[str, Any] | None:
    if record.forward_url is None:
        return None
    failed = record.forward_status is None
    raw = b"" if failed else record.forward_body or b""
    messages: Any = None
    if record.forward_status == 101:
        messages = json.loads(raw) if raw else {"messages": [], "dropped": 0}
        raw = b""
    return {
        "url": record.forward_url,
        "status": record.forward_status,
        "error": record.forward_error,
        "headers": record.forward_headers or [],
        "body": body_view(raw, record.forward_headers or []),
        "websocket": messages,
    }


def _signer_view(record: RequestRecord, replay_url: str | None) -> dict[str, Any] | None:
    provider = signing.detect(record.headers)
    if provider is None:
        return None
    has_env = signing.env_secret(provider) is not None
    # One-click signing is only for your own captures sent to local apps.
    local = (replay_url is not None
             and is_loopback(urllib.parse.urlsplit(replay_url).hostname or ""))
    return {
        "provider": provider,
        "label": signing.PROVIDERS[provider].label,
        "env_name": signing.PROVIDERS[provider].env_name,
        "has_env": has_env,
        "auto": has_env and local and not record.imported,
    }


def record_detail(record: RequestRecord, replay_url: str | None,
                  live: bool) -> dict[str, Any]:
    """Everything the inspector shows for one request."""
    return {
        "id": record.id,
        "timestamp": record.timestamp,
        "method": record.method,
        "path": record.path,
        "query_string": record.query_string,
        "headers": record.headers,
        "content_type": record.content_type,
        "body": body_view(record.body, record.headers),
        "status": record.status,
        "duration_ms": record.duration_ms,
        "is_replay": record.is_replay,
        "imported": record.imported,
        "live": live,
        "websocket": is_websocket_request(record.method, record.headers),
        "signer": _signer_view(record, replay_url),
        "upstream": _upstream_view(record),
        "replay_url": replay_url,
    }
