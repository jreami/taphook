"""Helpers for ordered ``(name, value)`` header lists."""

from __future__ import annotations

import re

from taphook.db import Headers

TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")

HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "proxy-connection", "te", "trailer", "trailers", "transfer-encoding", "upgrade",
})


def header_value(headers: Headers, wanted: str) -> str:
    """First value of a header, or an empty string."""
    return next((value for name, value in headers if name.lower() == wanted.lower()), "")


def header_tokens(headers: Headers, wanted: str) -> set[str]:
    """Lower-cased comma-separated items across every matching header."""
    return {
        token.strip().lower()
        for name, value in headers if name.lower() == wanted.lower()
        for token in value.split(",")
    }


def safe_headers(headers: Headers, drop: frozenset[str] = frozenset()) -> Headers:
    """Remove hop-by-hop headers, including those named by ``Connection``."""
    excluded = HOP_BY_HOP | header_tokens(headers, "connection") | drop
    return [(name, value) for name, value in headers if name.lower() not in excluded]


def one_line(value: str) -> str:
    """Stop a header value from starting a new header line."""
    return value.replace("\r", " ").replace("\n", " ")
