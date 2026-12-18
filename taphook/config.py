"""Server settings, limits and small shared helpers."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass

PREFIX = "/_taphook"

MAX_REQUEST_BYTES = 10 * 1024 * 1024
MAX_RESPONSE_BYTES = 50 * 1024 * 1024
MAX_IMPORT_BYTES = 20 * 1024 * 1024
MAX_REPLY_BYTES = 64 * 1024
MAX_REPLY_DELAY = 30.0


class RequestError(Exception):
    """A client error that is reported as a JSON response."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 4040
    forward: str | None = None
    timeout: float = 10.0
    allow_remote_dashboard: bool = False


@dataclass(frozen=True)
class CustomReply:
    """What capture-only mode answers instead of the default JSON."""

    status: int = 200
    body: str = ""
    content_type: str = "application/json"
    delay: float = 0.0

    def __post_init__(self) -> None:
        if type(self.status) is not int or not 200 <= self.status <= 599:
            raise ValueError("status must be a number from 200 to 599")
        if (not isinstance(self.body, str)
                or len(self.body.encode("utf-8", "replace")) > MAX_REPLY_BYTES):
            raise ValueError("body must be text of at most 64 KiB")
        if (not isinstance(self.content_type, str) or len(self.content_type) > 200
                or not all(32 <= ord(c) < 127 for c in self.content_type)):
            raise ValueError("invalid content type")
        if type(self.delay) not in (int, float) or not 0 <= self.delay <= MAX_REPLY_DELAY:
            raise ValueError("delay must be from 0 to 30 seconds")


def is_loopback(host: str) -> bool:
    """True for localhost names and loopback addresses."""
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return (mapped or address).is_loopback
