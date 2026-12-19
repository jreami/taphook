"""Send a stored request again, optionally edited and re-signed."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from typing import Any

from taphook import signing
from taphook.config import RequestError, is_loopback
from taphook.db import Headers, RequestRecord
from taphook.forwarding import (
    ForwardResult,
    encode_target,
    make_record,
    parse_target,
    send_upstream,
)
from taphook.headers import TOKEN
from taphook.transfer import REDACTED
from taphook.websocket import is_websocket_request

_OPTIONS = {"target_url", "method", "headers", "body", "sign"}


def parse_header_pairs(raw: object) -> Headers:
    """Accept ``{name: value}`` or ``[[name, value], ...]``."""
    pairs: list[Any]
    if isinstance(raw, dict):
        pairs = list(raw.items())
    elif isinstance(raw, list):
        pairs = raw
    else:
        raise RequestError(400, "headers must be an object or a list of pairs")
    headers: Headers = []
    for pair in pairs:
        if not (isinstance(pair, (list, tuple)) and len(pair) == 2
                and all(isinstance(item, str) for item in pair)):
            raise RequestError(400, "each header needs a string name and value")
        name, value = pair
        if (not TOKEN.fullmatch(name) or any(c in value for c in "\r\n\0")
                or any(ord(c) > 255 for c in value)):
            raise RequestError(400, f"invalid header: {name!r}")
        headers.append((name, value))
    return headers


def _parse_options(raw: bytes) -> dict[str, Any]:
    try:
        options: Any = json.loads(raw) if raw.strip() else {}
    except (ValueError, RecursionError):
        raise RequestError(400, "replay options must be valid JSON") from None
    if not isinstance(options, dict):
        raise RequestError(400, "replay options must be a JSON object")
    unknown = set(options) - _OPTIONS
    if unknown:
        raise RequestError(400, f"unknown replay option: {', '.join(sorted(unknown))}")
    return options


def _sign(option: object, headers: Headers, source: RequestRecord, body: bytes,
          target_host: str) -> Headers:
    """Apply ``true`` or ``{"provider": ..., "secret": ...}`` to the headers."""
    if option is True:
        option = {}
    if not isinstance(option, dict) or set(option) - {"provider", "secret"}:
        raise RequestError(400, "sign must be true or {provider, secret}")
    provider = option.get("provider") or signing.detect(source.headers)
    if not isinstance(provider, str) or provider not in signing.PROVIDERS:
        raise RequestError(400, "choose a signing provider: " + ", ".join(signing.PROVIDERS))
    secret = option.get("secret")
    if not secret:
        # A file someone sent you must never be signed with your own secret.
        if source.imported:
            raise RequestError(400, "imported requests are not signed with the saved "
                                    "secret; type the secret to sign this one")
        secret = signing.env_secret(provider)
        if secret is None:
            raise RequestError(400, "enter the signing secret, or set "
                                    + signing.PROVIDERS[provider].env_name)
        # A stored secret must not sign payloads for a remote server.
        if not is_loopback(target_host):
            raise RequestError(400, "the saved secret is only used for localhost "
                                    "targets; type the secret to sign for this one")
    if not isinstance(secret, str):
        raise RequestError(400, "secret must be text")
    if provider == "standard" and body != source.body:
        # Receivers may drop a repeated message id, so an edited body gets a new one.
        headers = [(n, v) for n, v in headers if n.lower() not in ("webhook-id", "svix-id")]
    try:
        return signing.sign(provider, headers, body, secret, int(time.time()))
    except ValueError as exc:
        raise RequestError(400, str(exc)) from None


def replay(source: RequestRecord, raw_options: bytes, default_url: str | None,
           timeout: float) -> tuple[RequestRecord, ForwardResult]:
    """Perform a replay and return the new record with its outcome."""
    if source.status == 101 or is_websocket_request(source.method, source.headers):
        raise RequestError(400, "WebSocket connections cannot be replayed")
    options = _parse_options(raw_options)

    method = options.get("method") or source.method
    if not isinstance(method, str) or not TOKEN.fullmatch(method):
        raise RequestError(400, "invalid method")
    method = method.upper()

    headers = (parse_header_pairs(options["headers"])
               if options.get("headers") is not None else list(source.headers))
    body = source.body
    override = options.get("body")
    if override is not None:
        text = override if isinstance(override, str) else json.dumps(override)
        body = text.encode("utf-8", "replace")
        # The new body is plain text, whatever the original was.
        headers = [(n, v) for n, v in headers if n.lower() != "content-encoding"]

    target = options.get("target_url")
    url = target or default_url
    if not url:
        raise RequestError(400, "no target: pass target_url or start taphook with --forward")
    if not isinstance(url, str):
        raise RequestError(400, "target_url must be a string")
    try:
        parts = parse_target(url)
    except ValueError as exc:
        raise RequestError(400, str(exc)) from None
    path, query = source.path, source.query_string
    if target:
        path, query = encode_target(parts.path or "/"), encode_target(parts.query)

    # Keep the stored headers consistent with the bytes actually sent.
    headers = [(n, str(len(body)) if n.lower() == "content-length" else v)
               for n, v in headers if v != REDACTED]
    if options.get("sign"):
        headers = _sign(options["sign"], headers, source, body, parts.hostname or "")

    result = send_upstream(method, url, headers, body, timeout)
    record = make_record(method, path, query, headers, body, url, result,
                         result.duration_ms, is_replay=True)
    # A replay of imported data stays untrusted, or it could launder the flag.
    return replace(record, imported=source.imported), result
