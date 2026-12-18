"""Read gzip and deflate bodies for display and search."""

from __future__ import annotations

import zlib

# Stops a small "decompression bomb" from exhausting memory.
MAX_DECODED_BYTES = 5 * 1024 * 1024


def decode_body(headers: list[tuple[str, str]], body: bytes) -> tuple[str, bytes] | None:
    """Return ``(encoding, data)`` for a compressed body, otherwise ``None``."""
    encoding = next((value.strip().lower() for name, value in headers
                     if name.lower() == "content-encoding"), "")
    if encoding in ("gzip", "x-gzip"):
        attempts: tuple[int, ...] = (16 + zlib.MAX_WBITS,)
    elif encoding == "deflate":
        attempts = (zlib.MAX_WBITS, -zlib.MAX_WBITS)
    else:
        return None
    for window in attempts:
        decoder = zlib.decompressobj(window)
        try:
            data = decoder.decompress(body, MAX_DECODED_BYTES + 1)
        except zlib.error:
            continue
        if decoder.eof and len(data) <= MAX_DECODED_BYTES:
            return encoding, data
    return None
