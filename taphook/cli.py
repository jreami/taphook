"""Command-line interface."""

from __future__ import annotations

import argparse
import os
import signal
import sqlite3
import sys
import threading
from collections.abc import Sequence
from datetime import datetime
from typing import TextIO

from taphook import __version__
from taphook.db import DEFAULT_DB_PATH, DEFAULT_MAX_BYTES, MEMORY, RequestRecord, RequestStore
from taphook.server import (
    PREFIX,
    CustomReply,
    ServerConfig,
    TaphookServer,
    is_loopback,
    parse_target,
)
from taphook.signing import PROVIDERS, env_secret

_CODES = {"bold": "1", "dim": "2", "red": "31", "green": "32",
          "yellow": "33", "blue": "34", "magenta": "35", "cyan": "36"}
_METHOD_COLORS = {"GET": "blue", "POST": "green", "PUT": "yellow",
                  "PATCH": "yellow", "DELETE": "red"}


def use_color(stream: TextIO) -> bool:
    return stream.isatty() and "NO_COLOR" not in os.environ


def paint(text: str, color: str, enabled: bool) -> str:
    return f"\x1b[{_CODES[color]}m{text}\x1b[0m" if enabled else text


def printable(text: str) -> str:
    """Stop request data from injecting terminal escape sequences."""
    return "".join(char if char.isprintable() else "?" for char in text)


def format_log_line(record: RequestRecord, color: bool) -> str:
    moment = datetime.fromisoformat(record.timestamp).astimezone().strftime("%H:%M:%S")
    status = record.status
    status_color = ("green" if status < 300 else "cyan" if status < 400
                    else "yellow" if status < 500 else "red")
    target = record.path + (f"?{record.query_string}" if record.query_string else "")
    line = "  ".join((
        paint(moment, "dim", color),
        paint(f"{printable(record.method):<7}", _METHOD_COLORS.get(record.method, "magenta"),
              color),
        paint(f"{status:>3}", status_color, color),
        paint(f"{record.duration_ms:>8.1f}ms", "dim", color),
        printable(target),
    ))
    if record.is_replay:
        line += "  " + paint("REPLAY", "magenta", color)
    if record.forward_error:
        line += "  " + paint(printable(record.forward_error), "red", color)
    return line


def startup_banner(rows: Sequence[tuple[str, str]], unicode_ok: bool) -> str:
    """Draw an aligned box around label/value rows."""
    tl, tr, bl, br, h, v = "╭╮╰╯─│" if unicode_ok else "++++-|"
    title = f"taphook {__version__}"
    label_width = max(len(label) for label, _ in rows)
    lines = [f"{label:<{label_width}}  {value}" for label, value in rows]
    width = max(len(title), *(len(line) for line in lines))
    body = "\n".join(f"{v}  {line:<{width}}  {v}" for line in [title, "", *lines])
    return f"{tl}{h * (width + 4)}{tr}\n{body}\n{bl}{h * (width + 4)}{br}"


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _positive_float(value: str) -> float:
    number = float(value)
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("must be a positive number")
    return number


def _port(value: str) -> int:
    if not (value.isascii() and value.isdigit()):
        raise argparse.ArgumentTypeError("must be a number from 0 to 65535")
    number = int(value)
    if not 0 <= number <= 65535:
        raise argparse.ArgumentTypeError("must be between 0 and 65535")
    return number


def _reply_status(value: str) -> int:
    if not (value.isascii() and value.isdigit() and 200 <= int(value) <= 599):
        raise argparse.ArgumentTypeError("must be a number from 200 to 599")
    return int(value)


def _forward_url(value: str) -> str:
    try:
        parse_target(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="taphook",
        description="Capture, inspect and replay webhooks locally.",
    )
    parser.add_argument("--port", type=_port, default=4040, help="listen port (default: 4040)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address (default: 127.0.0.1)")
    parser.add_argument("--forward", type=_forward_url, metavar="URL",
                        help="proxy captured requests to this base URL")
    storage = parser.add_mutually_exclusive_group()
    storage.add_argument("--db", default=str(DEFAULT_DB_PATH), metavar="PATH",
                         help=f"SQLite file (default: {DEFAULT_DB_PATH})")
    storage.add_argument("--in-memory", action="store_true",
                         help="keep requests in memory only")
    parser.add_argument("--max-storage", type=_positive_int, default=DEFAULT_MAX_BYTES >> 20,
                        metavar="MB",
                        help="keep at most this many megabytes of captures "
                             "(default: %(default)s)")
    parser.add_argument("--max-requests", type=_positive_int, default=500, metavar="N",
                        help="requests to retain (default: 500)")
    parser.add_argument("--timeout", type=_positive_float, default=10.0, metavar="SECONDS",
                        help="upstream socket timeout (default: 10.0)")
    parser.add_argument("--reply-status", type=_reply_status, metavar="CODE",
                        help="status to answer with when not forwarding (default: 200)")
    parser.add_argument("--reply-body", metavar="TEXT",
                        help="body to answer with when not forwarding")
    parser.add_argument("--allow-remote-dashboard", action="store_true",
                        help="let other computers open the dashboard by IP address; there is no "
                             "password, so anyone who can reach it can read, replay and delete")
    parser.add_argument("--quiet", action="store_true", help="no banner or request log")
    parser.add_argument("--version", action="version", version=f"taphook {__version__}")
    return parser


def _points_at_self(forward: str, host: str, port: int) -> bool:
    parts = parse_target(forward)
    target_port = parts.port or (443 if parts.scheme == "https" else 80)
    local = {"localhost", "127.0.0.1", "::1", "0.0.0.0", host.lower()}
    return target_port == port and (parts.hostname or "") in local


def _raise_interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.forward and _points_at_self(args.forward, args.host, args.port):
        parser.error("--forward points at taphook itself, which would loop forever")

    reply = None
    if args.reply_status is not None or args.reply_body is not None:
        if args.forward:
            parser.error("--reply-status and --reply-body cannot be used with --forward")
        try:
            reply = CustomReply(args.reply_status or 200, args.reply_body or "")
        except ValueError as exc:
            parser.error(str(exc))

    color = use_color(sys.stdout)
    if color and os.name == "nt":
        os.system("")  # Enables ANSI processing in the Windows console.
    print_lock = threading.Lock()

    def log(record: RequestRecord) -> None:
        with print_lock:
            try:
                print(format_log_line(record, color), flush=True)
            except (OSError, UnicodeError):
                pass  # A closed or limited console must not break capture.

    try:
        store = RequestStore(MEMORY if args.in_memory else args.db, args.max_requests,
                             args.max_storage << 20)
    except (OSError, sqlite3.Error) as exc:
        print(f"taphook: cannot open database: {exc}", file=sys.stderr)
        return 1

    config = ServerConfig(args.host, args.port, args.forward, args.timeout,
                          args.allow_remote_dashboard)
    try:
        server = TaphookServer(config, store, None if args.quiet else log)
    except OSError as exc:
        store.close()
        print(f"taphook: cannot listen on {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 1
    server.reply = reply

    if not args.quiet:
        shown = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(args.host, args.host)
        if ":" in shown:
            shown = f"[{shown}]"
        base = f"http://{shown}:{server.server_port}"
        rows = [
            ("Capture URL", f"{base}/"),
            ("Dashboard", f"{base}{PREFIX}"),
            ("Forward to", args.forward or "(capture only)"),
            ("Storage", store.path),
        ]
        signers = ", ".join(p for p in PROVIDERS if env_secret(p))
        if signers:
            rows.append(("Signing", signers))
        banner = startup_banner(rows, unicode_ok=True)
        try:
            banner.encode(sys.stdout.encoding or "ascii")
        except (UnicodeError, LookupError):
            banner = startup_banner(rows, unicode_ok=False)
        print(paint(banner, "magenta", color))
        print(paint("Press Ctrl+C to stop.\n", "dim", color), flush=True)
    if not is_loopback(args.host):
        risk = ("read, replay and delete captured requests" if args.allow_remote_dashboard
                else "send requests to it (the dashboard stays on this computer)")
        print(f"taphook: warning: listening beyond localhost. Anyone who can reach this "
              f"port can {risk}. Webhook endpoints have no password or rate limit, and "
              f"each connection gets its own thread, so put a firewall in front of it.",
              file=sys.stderr, flush=True)

    signal.signal(signal.SIGTERM, _raise_interrupt)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()
    return 0
