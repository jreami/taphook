"""Tests for the command-line entry point."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

from taphook import __version__, cli
from taphook.server import TaphookServer


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


class ArgumentTests(unittest.TestCase):
    def test_numbers_are_validated(self) -> None:
        self.assertEqual(cli._positive_int("5"), 5)
        self.assertEqual(cli._positive_float("0.5"), 0.5)
        self.assertEqual(cli._port("0"), 0)
        self.assertEqual(cli._port("65535"), 65535)
        self.assertEqual(cli._reply_status("204"), 204)
        for check, bad in [
            (cli._positive_int, "0"), (cli._positive_float, "0"),
            (cli._positive_float, "inf"), (cli._port, "65536"),
            (cli._port, "-1"), (cli._port, "http"), (cli._reply_status, "199"),
            (cli._reply_status, "600"), (cli._reply_status, "ok"),
        ]:
            with self.subTest(check=check.__name__, value=bad):
                with self.assertRaises(argparse.ArgumentTypeError):
                    check(bad)

    def test_forward_url_must_be_a_valid_target(self) -> None:
        self.assertEqual(cli._forward_url("http://localhost:3000"), "http://localhost:3000")
        with self.assertRaises(argparse.ArgumentTypeError):
            cli._forward_url("ftp://example.com")

    def test_detects_a_forward_target_that_is_taphook_itself(self) -> None:
        self.assertTrue(cli._points_at_self("http://localhost:8080", "127.0.0.1", 8080))
        self.assertTrue(cli._points_at_self("http://0.0.0.0:8080/x", "127.0.0.1", 8080))
        self.assertFalse(cli._points_at_self("http://localhost:3000", "127.0.0.1", 8080))
        self.assertFalse(cli._points_at_self("http://example.com:8080", "127.0.0.1", 8080))

    def test_color_helpers(self) -> None:
        self.assertEqual(cli.paint("x", "red", False), "x")
        self.assertEqual(cli.paint("x", "red", True), "\x1b[31mx\x1b[0m")
        self.assertFalse(cli.use_color(io.StringIO()))


class MainTests(unittest.TestCase):
    def run_main(self, *argv: str, serve: bool = True) -> tuple[int, str, str]:
        """Run main() without starting a real server loop; return code and output."""
        out, err = io.StringIO(), io.StringIO()
        previous = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        patched = mock.patch.object(TaphookServer, "serve_forever",
                                    side_effect=KeyboardInterrupt)
        with contextlib.ExitStack() as stack:
            if serve:
                stack.enter_context(patched)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    @contextlib.contextmanager
    def expect_usage_error(self) -> Iterator[io.StringIO]:
        err = io.StringIO()
        never = mock.patch.object(TaphookServer, "serve_forever",
                                  side_effect=AssertionError("server must not start"))
        with never, contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            yield err
        self.assertEqual(raised.exception.code, 2)

    def test_clean_start_prints_the_urls_and_stops_on_ctrl_c(self) -> None:
        code, out, err = self.run_main("--in-memory", "--port", str(free_port()))
        self.assertEqual(code, 0)
        self.assertIn("Capture URL", out)
        self.assertIn("Dashboard", out)
        self.assertIn("Ctrl+C", out)
        self.assertEqual(err, "")

    def test_quiet_mode_prints_no_banner(self) -> None:
        code, out, _ = self.run_main("--in-memory", "--quiet", "--port", str(free_port()))
        self.assertEqual((code, out), (0, ""))

    def test_listening_beyond_localhost_warns(self) -> None:
        _, _, err = self.run_main("--in-memory", "--quiet", "--host", "0.0.0.0",
                                  "--port", str(free_port()))
        self.assertIn("listening beyond localhost", err)
        self.assertIn("send requests to it", err)

    def test_remote_dashboard_warning_names_the_larger_risk(self) -> None:
        _, _, err = self.run_main("--in-memory", "--quiet", "--host", "0.0.0.0",
                                  "--allow-remote-dashboard", "--port", str(free_port()))
        self.assertIn("read, replay and delete", err)

    def test_saved_secrets_in_the_environment_are_listed(self) -> None:
        with mock.patch.dict(os.environ, {"TAPHOOK_STRIPE_SECRET": "x"}):
            _, out, _ = self.run_main("--in-memory", "--port", str(free_port()))
        self.assertIn("stripe", out)

    def test_a_busy_port_is_reported_not_raised(self) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            port = sock.getsockname()[1]
            code, _, err = self.run_main("--in-memory", "--port", str(port), serve=False)
        self.assertEqual(code, 1)
        self.assertIn("cannot listen", err)

    def test_an_unusable_database_path_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            code, _, err = self.run_main("--db", folder, "--port", str(free_port()), serve=False)
        self.assertEqual(code, 1)
        self.assertIn("cannot open database", err)

    def test_forwarding_to_itself_is_refused(self) -> None:
        port = free_port()
        with self.expect_usage_error() as err:
            cli.main(["--in-memory", "--port", str(port), "--forward", f"http://localhost:{port}"])
        self.assertIn("loop forever", err.getvalue())

    def test_custom_replies_cannot_be_combined_with_forwarding(self) -> None:
        with self.expect_usage_error() as err:
            cli.main(["--in-memory", "--forward", "http://localhost:3000", "--reply-status", "202"])
        self.assertIn("cannot be used with --forward", err.getvalue())

    def test_an_invalid_reply_is_a_usage_error(self) -> None:
        with self.expect_usage_error():
            cli.main(["--in-memory", "--reply-body", "x" * 70_000])


class ModuleEntryTests(unittest.TestCase):
    def test_python_dash_m_prints_the_version(self) -> None:
        root = Path(__file__).resolve().parent.parent
        result = subprocess.run([sys.executable, "-m", "taphook", "--version"], cwd=root,
                                capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), f"taphook {__version__}")


if __name__ == "__main__":
    unittest.main()
