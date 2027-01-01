"""The server side of the browser demo.

taphook's own request store, views, statistics, re-signing and replay answer the
dashboard's API calls inside the page (Pyodide). Nothing leaves the browser: replays
go to a pretend app on ``localhost:3000`` instead of the network.
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from taphook import api, forwarding, signing
from taphook import replay as replay_module
from taphook.config import PREFIX, RequestError, ServerConfig
from taphook.db import MEMORY, Headers, RequestRecord, RequestStore
from taphook.forwarding import ForwardResult, make_record

APP = "http://localhost:3000"
DEMO_SECRET = "demo-secret"  # Not a real credential: it only signs the sample requests.


def pretend_app(method: str, url: str, headers: Headers, body: bytes,
                timeout: float) -> ForwardResult:
    """Stand in for the developer's handler, so a replay has somewhere to go."""
    parts = urllib.parse.urlsplit(url)
    if parts.hostname not in ("localhost", "127.0.0.1") or parts.port != 3000:
        return ForwardResult(2.4, error="ConnectionRefusedError: nothing is listening there "
                                        "(the demo app is at http://localhost:3000)")
    if body.lstrip()[:1] in (b"{", b"["):
        try:
            json.loads(body)
        except ValueError:
            return ForwardResult(6.8, status=400, headers=[("Content-Type", "application/json")],
                                 body=b'{"error": "body is not valid JSON"}')
    reply = {"received": True, "path": parts.path}
    return ForwardResult(11.3, status=200, headers=[("Content-Type", "application/json")],
                         body=json.dumps(reply).encode())


class Demo:
    """The few things of a running taphook server that the API code looks at."""

    def __init__(self) -> None:
        self.config = ServerConfig(host="localhost", port=4040)
        self.store = RequestStore(MEMORY, 500)
        self.reply = None
        self.live: set[str] = set()
        self.dashboard_url = "http://localhost:4040" + PREFIX

    def default_replay_url(self, record: RequestRecord) -> str:
        query = f"?{record.query_string}" if record.query_string else ""
        return APP + record.path + query

    def save(self, record: RequestRecord) -> None:
        self.store.add(record)


class Handler:
    """A request the API code can answer, collecting the reply instead of sending it."""

    def __init__(self, server: Demo, method: str, path: str, headers: Mapping[str, str]) -> None:
        self.server = server
        self.command = method
        self.path = path
        self.headers = dict(headers)
        self.client_address = ("127.0.0.1", 0)
        self.status = 200
        self.reply_headers: Headers = []
        self.reply_body = b""

    def send_bytes(self, status: int, headers: Headers, body: bytes) -> None:
        self.status, self.reply_headers, self.reply_body = status, headers, body

    def send_json(self, status: int, payload: object) -> None:
        self.send_bytes(status, [("Content-Type", "application/json")],
                        json.dumps(payload).encode())


def _signed(provider: str, headers: Headers, body: bytes, now: float) -> Headers:
    return signing.sign(provider, headers, body, DEMO_SECRET, int(now))


def _sample(server: Demo) -> None:
    """A realistic afternoon of webhooks, so the dashboard opens with something to explore."""
    now = time.time()

    def add(minutes_ago: float, method: str, path: str, body: str, headers: Headers,
            status: int | None = 200, answer: str = '{"received": true}',
            duration: float = 12.0, query: str = "") -> None:
        data = body.encode()
        base: Headers = [("Host", "localhost:4040"), ("Content-Length", str(len(data))), *headers]
        if data:
            base.insert(1, ("Content-Type", _content_type(body)))
        stamp = now - minutes_ago * 60
        if status is None:  # The app was down.
            result = ForwardResult(duration, error="ConnectionRefusedError: [Errno 111] "
                                                   "Connection refused")
        else:
            result = ForwardResult(duration, status=status,
                                   headers=[("Content-Type", "application/json")],
                                   body=answer.encode())
        record = make_record(method, path, query, base, data, APP + path, result, duration)
        when = datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="milliseconds")
        server.store.add(replace(record, timestamp=when))

    stripe = [("User-Agent", "Stripe/1.0 (+https://stripe.com/docs/webhooks)")]
    github = [("User-Agent", "GitHub-Hookshot/3f2a9c1"), ("X-GitHub-Event", "push")]

    def stripe_event(minutes_ago: float, kind: str, data: str, **more: Any) -> None:
        body = json.dumps({"id": f"evt_{int(minutes_ago * 977) + 1000}", "type": kind,
                           "data": {"object": json.loads(data)}, "livemode": False})
        headers = _signed("stripe", stripe, body.encode(), now - minutes_ago * 60)
        add(minutes_ago, "POST", "/webhooks/stripe", body, headers, **more)

    body = json.dumps({"ref": "refs/heads/main", "pusher": {"name": "jreami"},
                       "repository": {"full_name": "jreami/taphook"},
                       "head_commit": {"message": "Add the new logo"}})
    add(118, "POST", "/webhooks/github", body,
        _signed("github", github, body.encode(), now - 118 * 60), duration=9.1)

    body = json.dumps({"id": 1042, "email": "sam@example.com", "total_price": "84.00",
                       "currency": "USD", "line_items": [{"title": "Desk lamp", "quantity": 2}]})
    add(96, "POST", "/webhooks/shopify", body,
        _signed("shopify", [("X-Shopify-Topic", "orders/create")], body.encode(), now - 96 * 60),
        duration=14.6)

    stripe_event(74, "charge.succeeded", '{"id": "ch_3Qx1", "amount": 2400, "currency": "usd"}',
                 duration=10.2)
    stripe_event(58, "payment_intent.payment_failed",
                 '{"id": "pi_3Qx2", "amount": 9900, "currency": "usd", "last_payment_error": '
                 '{"code": "card_declined"}}',
                 status=500, answer='{"error": "KeyError: \'customer\'"}', duration=31.4)
    add(41, "POST", "/webhooks/slack", "command=%2Fdeploy&text=staging&user_name=sam",
        [("User-Agent", "Slackbot 1.0 (+https://api.slack.com/robots)")], duration=8.7)
    add(33, "GET", "/health", "", [("User-Agent", "UptimeBot/2.1")], query="source=uptime",
        answer='{"status": "ok"}', duration=3.2)
    stripe_event(25, "customer.subscription.updated", '{"id": "sub_1Lm", "status": "active"}',
                 status=None, duration=2.6)
    stripe_event(12, "invoice.paid",
                 '{"id": "in_1Qx3", "amount_paid": 4200, "currency": "usd", "customer": "cus_8Q2"}',
                 duration=12.9)
    add(5, "PUT", "/orders/1042", '{"status": "shipped"}', [("User-Agent", "curl/8.5.0")],
        status=404, answer='{"error": "order not found"}', duration=5.4)
    github_issue = json.dumps({"action": "opened", "issue": {"number": 7, "title": "Add a demo"}})
    add(2, "POST", "/webhooks/github", github_issue,
        _signed("github", [("User-Agent", "GitHub-Hookshot/3f2a9c1"),
                           ("X-GitHub-Event", "issues")], github_issue.encode(), now - 120),
        duration=10.8)


def _content_type(body: str) -> str:
    if body.startswith(("{", "[")):
        return "application/json"
    return "application/x-www-form-urlencoded" if "=" in body else "text/plain"


def _capture(server: Demo, method: str, path: str, query: str, headers: Mapping[str, str],
             body: bytes) -> Handler:
    """Record a request sent to the demo's own address, like the real capture route."""
    handler = Handler(server, method, path, headers)
    received: Headers = [("Host", "localhost:4040"), ("User-Agent", "taphook demo"),
                         ("Content-Length", str(len(body)))]
    received += [(name.title(), value) for name, value in headers.items()
                 if name.lower() not in ("host", "content-length")]
    record = make_record(method, path, query, received, body, None, None, 0.4)
    server.save(record)
    handler.send_json(200, {"status": "captured", "id": record.id,
                            "dashboard": server.dashboard_url})
    return handler


SERVER = Demo()
replay_module.send_upstream = pretend_app  # type: ignore[attr-defined]
forwarding.send_upstream = pretend_app
for _provider in ("stripe", "github", "shopify"):
    os.environ[signing.PROVIDERS[_provider].env_name] = DEMO_SECRET
_sample(SERVER)


def browser_call(method: str, url: str, headers_json: str, body: str) -> str:
    """Answer one request from the page and describe the reply as JSON."""
    parts = urllib.parse.urlsplit(url)
    headers = {"Host": "localhost", **json.loads(headers_json)}
    data = body.encode("utf-8")
    try:
        if parts.path.startswith(PREFIX):
            handler = Handler(SERVER, method, url, headers)
            api.handle(handler, parts.path[len(PREFIX):],  # type: ignore[arg-type]
                       parts.query, data)
        else:
            handler = _capture(SERVER, method, parts.path, parts.query, headers, data)
    except RequestError as exc:
        handler = Handler(SERVER, method, url, headers)
        handler.send_json(exc.status, {"error": exc.message})
    return json.dumps({
        "status": handler.status,
        "headers": handler.reply_headers,
        "body": base64.b64encode(handler.reply_body).decode("ascii"),
    })


__all__ = ["browser_call"]
