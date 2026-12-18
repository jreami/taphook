"""Re-sign replayed webhooks so they pass the receiver's signature check.

Secrets are used in memory only. They are never stored, logged or sent to the
browser.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from taphook.db import Headers
from taphook.headers import header_value

Signer = Callable[[Headers, bytes, str, int], Headers]


@dataclass(frozen=True)
class Provider:
    label: str
    markers: tuple[str, ...]  # Headers that identify the provider.
    env_name: str
    sign: Signer


def _mac(secret: str | bytes, message: bytes, algorithm: str = "sha256") -> hmac.HMAC:
    key = secret.encode("utf-8") if isinstance(secret, str) else secret
    return hmac.new(key, message, getattr(hashlib, algorithm))


def _hex(secret: str, message: bytes, algorithm: str = "sha256") -> str:
    return _mac(secret, message, algorithm).hexdigest()


def _b64(secret: str | bytes, message: bytes) -> str:
    return base64.b64encode(_mac(secret, message).digest()).decode("ascii")


def _set(headers: Headers, name: str, value: str) -> Headers:
    """Replace every ``name`` header with one value, keeping its position."""
    result: Headers = []
    placed = False
    for existing, old in headers:
        if existing.lower() != name.lower():
            result.append((existing, old))
        elif not placed:
            result.append((existing, value))
            placed = True
    if not placed:
        result.append((name, value))
    return result


def _stripe(headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    mac = _hex(secret, f"{now}.".encode() + body)
    return _set(headers, "Stripe-Signature", f"t={now},v1={mac}")


def _github(headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    signed = _set(headers, "X-Hub-Signature-256", "sha256=" + _hex(secret, body))
    if header_value(headers, "x-hub-signature"):
        signed = _set(signed, "X-Hub-Signature", "sha1=" + _hex(secret, body, "sha1"))
    return signed


def _shopify(headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    return _set(headers, "X-Shopify-Hmac-Sha256", _b64(secret, body))


def _slack(headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    stamped = _set(headers, "X-Slack-Request-Timestamp", str(now))
    return _set(stamped, "X-Slack-Signature",
                "v0=" + _hex(secret, f"v0:{now}:".encode() + body))


def _standard(headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    """Standard Webhooks (standardwebhooks.com), including the ``svix-`` header variant."""
    prefix = "svix" if header_value(headers, "svix-signature") else "webhook"
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if not key:
        raise ValueError("this provider needs a base64 secret, usually starting with whsec_")
    message_id = header_value(headers, f"{prefix}-id") or f"msg_{uuid.uuid4().hex}"
    signature = _b64(key, f"{message_id}.{now}.".encode() + body)
    signed = _set(headers, f"{prefix}-id", message_id)
    signed = _set(signed, f"{prefix}-timestamp", str(now))
    return _set(signed, f"{prefix}-signature", "v1," + signature)


def _paddle(headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    mac = _hex(secret, f"{now}:".encode() + body)
    return _set(headers, "Paddle-Signature", f"ts={now};h1={mac}")


def _linear(headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    return _set(headers, "Linear-Signature", _hex(secret, body))


def _zoom(headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    stamped = _set(headers, "X-Zm-Request-Timestamp", str(now))
    return _set(stamped, "X-Zm-Signature",
                "v0=" + _hex(secret, f"v0:{now}:".encode() + body))


def _dropbox(headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    return _set(headers, "X-Dropbox-Signature", _hex(secret, body))


def _typeform(headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    return _set(headers, "Typeform-Signature", "sha256=" + _b64(secret, body))


PROVIDERS: dict[str, Provider] = {
    "stripe": Provider("Stripe", ("stripe-signature",), "TAPHOOK_STRIPE_SECRET", _stripe),
    "github": Provider("GitHub", ("x-hub-signature-256", "x-hub-signature"),
                       "TAPHOOK_GITHUB_SECRET", _github),
    "shopify": Provider("Shopify", ("x-shopify-hmac-sha256",),
                        "TAPHOOK_SHOPIFY_SECRET", _shopify),
    "slack": Provider("Slack", ("x-slack-signature",), "TAPHOOK_SLACK_SECRET", _slack),
    "standard": Provider("Standard Webhooks",
                         ("webhook-signature", "svix-signature"),
                         "TAPHOOK_STANDARD_SECRET", _standard),
    "paddle": Provider("Paddle", ("paddle-signature",), "TAPHOOK_PADDLE_SECRET", _paddle),
    "linear": Provider("Linear", ("linear-signature",), "TAPHOOK_LINEAR_SECRET", _linear),
    "zoom": Provider("Zoom", ("x-zm-signature",), "TAPHOOK_ZOOM_SECRET", _zoom),
    "dropbox": Provider("Dropbox", ("x-dropbox-signature",),
                        "TAPHOOK_DROPBOX_SECRET", _dropbox),
    "typeform": Provider("Typeform", ("typeform-signature",),
                         "TAPHOOK_TYPEFORM_SECRET", _typeform),
}


def detect(headers: Headers) -> str | None:
    """Name the provider whose signature header is present."""
    names = {name.lower() for name, _ in headers}
    return next((key for key, provider in PROVIDERS.items()
                 if names.intersection(provider.markers)), None)


def env_secret(provider: str) -> str | None:
    return os.environ.get(PROVIDERS[provider].env_name) or None


def sign(provider: str, headers: Headers, body: bytes, secret: str, now: int) -> Headers:
    """Return ``headers`` carrying a fresh signature over ``body``."""
    if provider not in PROVIDERS:
        raise ValueError(f"unknown signing provider: {provider!r}")
    return PROVIDERS[provider].sign(headers, body, secret, now)
