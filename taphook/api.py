"""The dashboard page and its REST API, all under ``/_taphook``."""

from __future__ import annotations

import ipaddress
import json
import time
import urllib.parse
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from taphook import __version__, signing
from taphook.config import PREFIX, CustomReply, RequestError, is_loopback
from taphook.db import Headers, RequestRecord
from taphook.replay import replay
from taphook.stats import compute_stats
from taphook.transfer import export_requests, parse_import
from taphook.ui import DASHBOARD_HTML
from taphook.views import record_detail

if TYPE_CHECKING:
    from taphook.server import TaphookHandler

_WINDOWS = ("900", "3600", "86400", "all")
_PAGE_HEADERS: Headers = [
    ("Content-Type", "text/html; charset=utf-8"),
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Content-Security-Policy",
     "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
     "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
     "frame-ancestors 'none'"),
]


def check_access(handler: TaphookHandler) -> None:
    """Keep other machines, websites and public tunnels away from captured data."""
    config = handler.server.config
    if not (config.allow_remote_dashboard or is_loopback(str(handler.client_address[0]))):
        raise RequestError(403, "dashboard only accepts this computer; "
                                "start with --allow-remote-dashboard to change that")
    host = handler.headers.get("Host", "")
    try:
        name = urllib.parse.urlsplit("//" + host).hostname or ""
    except ValueError:
        name = ""
    if not (name == "localhost" or name.endswith(".localhost") or name == config.host.lower()):
        try:
            ipaddress.ip_address(name)
        except ValueError:  # A DNS name: a tunnel or DNS rebinding.
            raise RequestError(403, "dashboard is only available via localhost "
                                    "or an IP address") from None
    if any(handler.headers.get(h) for h in ("X-Forwarded-For", "X-Forwarded-Host", "Forwarded")):
        raise RequestError(403, "dashboard is not available through a proxy or tunnel")
    # Browsers label requests started by other sites; none may touch the API.
    if ("/api/" in handler.path
            and handler.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")):
        raise RequestError(403, "cross-site request rejected")
    origin = handler.headers.get("Origin")
    if (handler.command not in ("GET", "HEAD") and origin is not None
            and origin not in (f"http://{host}", f"https://{host}")):
        raise RequestError(403, "cross-origin request rejected")


def handle(handler: TaphookHandler, route: str, query: str, body: bytes) -> None:
    """Answer a request for ``/_taphook`` + ``route``."""
    check_access(handler)
    method = "GET" if handler.command == "HEAD" else handler.command
    params = urllib.parse.parse_qs(query)
    server = handler.server
    collection, _, item = route.removeprefix("/api/").partition("/")

    if route == "" and method == "GET":
        handler.send_bytes(200, _PAGE_HEADERS, DASHBOARD_HTML.encode("utf-8"))
    elif route == "/api/requests" and method == "GET":
        wanted = params.get("method", [""])[0]
        items = server.store.list(params.get("q", [""])[0],
                                  "" if wanted.upper() == "ALL" else wanted)
        handler.send_json(200, {"requests": [asdict(entry) for entry in items]})
    elif route == "/api/requests" and method == "DELETE":
        handler.send_json(200, {"status": "cleared", "deleted": server.store.clear()})
    elif route.startswith("/api/") and collection == "requests" and item and method == "GET":
        handler.send_json(200, _detail(handler, _find(handler, item)))
    elif route.startswith("/api/") and collection == "replay" and item and method == "POST":
        _replay(handler, _find(handler, item), body)
    elif route == "/api/stats" and method == "GET":
        _stats(handler, params.get("window", ["all"])[0])
    elif route == "/api/info" and method == "GET":
        _info(handler)
    elif route == "/api/reply" and method in ("GET", "PUT", "DELETE"):
        _reply_settings(handler, method, body)
    elif route == "/api/export" and method == "GET":
        _export(handler, params)
    elif route == "/api/import" and method == "POST":
        _import(handler, body)
    else:
        raise RequestError(404, "unknown taphook route")


def _find(handler: TaphookHandler, request_id: str) -> RequestRecord:
    record = handler.server.store.get(request_id)
    if record is None:
        raise RequestError(404, "request not found")
    return record


def _detail(handler: TaphookHandler, record: RequestRecord) -> dict[str, Any]:
    server = handler.server
    return record_detail(record, server.default_replay_url(record), record.id in server.live)


def _replay(handler: TaphookHandler, source: RequestRecord, options: bytes) -> None:
    server = handler.server
    record, result = replay(source, options, server.default_replay_url(source),
                            server.config.timeout)
    server.save(record)
    handler.send_json(200 if result.status is not None else result.error_status, {
        "id": record.id,
        "ok": result.status is not None,
        "status": record.status,
        "error": result.error,
        "request": _detail(handler, record),
    })


def _stats(handler: TaphookHandler, window: str) -> None:
    if window not in _WINDOWS:
        raise RequestError(400, "window must be 900, 3600, 86400 or all")
    handler.send_json(200, compute_stats(
        handler.server.store.list(), None if window == "all" else int(window), time.time()))


def _info(handler: TaphookHandler) -> None:
    server = handler.server
    handler.send_json(200, {
        "version": __version__,
        "forward": server.config.forward,
        "timeout": server.config.timeout,
        "storage": server.store.path,
        "max_requests": server.store.max_requests,
        # Names only. Secret values never leave the process.
        "signing": [name for name in signing.PROVIDERS if signing.env_secret(name)],
        "providers": [{"id": name, "label": provider.label, "env_name": provider.env_name}
                      for name, provider in signing.PROVIDERS.items()],
    })


def _reply_settings(handler: TaphookHandler, method: str, raw: bytes) -> None:
    server = handler.server
    if method == "PUT":
        try:
            server.reply = CustomReply(**json.loads(raw))
        except (ValueError, TypeError, RecursionError) as exc:
            raise RequestError(400, f"invalid reply settings: {exc}") from None
    elif method == "DELETE":
        server.reply = None
    handler.send_json(200, {
        "reply": None if server.reply is None else asdict(server.reply),
        "forwarding": server.config.forward is not None,
    })


def _export(handler: TaphookHandler, params: dict[str, list[str]]) -> None:
    store = handler.server.store
    wanted = params.get("id") or [entry.id for entry in store.list()]
    records = [record for record in map(store.get, wanted) if record is not None]
    redact = params.get("redact", ["1"])[0] != "0"
    handler.send_bytes(200, [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Disposition", 'attachment; filename="taphook-requests.json"'),
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
    ], json.dumps(export_requests(records[::-1], redact), indent=2).encode("utf-8"))


def _import(handler: TaphookHandler, raw: bytes) -> None:
    try:
        records = parse_import(json.loads(raw), PREFIX)
    except (ValueError, RecursionError) as exc:
        raise RequestError(400, f"could not import: {exc}") from None
    handler.server.store.add(*records)
    handler.send_json(200, {"imported": len(records)})
