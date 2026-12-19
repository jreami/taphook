"""End-to-end tests for signing, replies, import/export and compressed bodies."""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import io
import json
import os
import sqlite3
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr
from pathlib import Path
from typing import Any
from unittest import mock

from taphook import signing
from taphook.cli import main
from taphook.compression import MAX_DECODED_BYTES, decode_body
from taphook.db import RequestStore
from taphook.server import TaphookServer, is_loopback
from tests.test_taphook import TaphookTestCase

BODY = b'{"type":"invoice.paid"}'
SECRET = "whsec_test_secret"
API = "/_taphook/api"


def mac(message: bytes, secret: str = SECRET) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


class SigningTests(TaphookTestCase):
    def test_github_documented_example(self) -> None:
        headers = signing.sign("github", [("X-Hub-Signature-256", "sha256=old")],
                               b"Hello, World!", "It's a Secret to Everybody", 0)
        self.assertEqual(headers, [("X-Hub-Signature-256",
                                    "sha256=757107ea0eb2509fc211221cce984b8a"
                                    "37570b6d7586c22c46f4379c8b043e17")])

    def test_every_provider_format(self) -> None:
        stripe = dict(signing.sign("stripe", [], BODY, SECRET, 1700000000))
        self.assertEqual(stripe["Stripe-Signature"],
                         f"t=1700000000,v1={mac(b'1700000000.' + BODY)}")
        shopify = dict(signing.sign("shopify", [], BODY, SECRET, 0))
        self.assertEqual(base64.b64decode(shopify["X-Shopify-Hmac-Sha256"]).hex(), mac(BODY))
        slack = dict(signing.sign("slack", [], BODY, SECRET, 42))
        self.assertEqual(slack["X-Slack-Request-Timestamp"], "42")
        self.assertEqual(slack["X-Slack-Signature"], "v0=" + mac(b"v0:42:" + BODY))
        self.assertEqual(signing.detect([("STRIPE-SIGNATURE", "x")]), "stripe")
        self.assertIsNone(signing.detect([("X-Other", "x")]))

    def capture_stripe(self, box: TaphookServer) -> str:
        self.call(box, "POST", "/hook", BODY, {"Stripe-Signature": "t=1,v1=old"})
        return str(self.listing(box)[0]["id"])

    def test_replay_with_typed_secret_is_never_stored(self) -> None:
        upstream, url = self.upstream()
        box = self.taphook()
        request_id = self.capture_stripe(box)
        response = self.replay(box, request_id, {
            "target_url": url, "body": '{"edited":1}',
            "sign": {"provider": "stripe", "secret": SECRET}})
        self.assertEqual(response.status, 200)
        sent = dict(upstream.received[0].headers)["Stripe-Signature"]
        stamp, signature = (part.split("=", 1)[1] for part in sent.split(","))
        self.assertEqual(signature, mac(f'{stamp}.{{"edited":1}}'.encode()))
        dump = "\n".join(box.store._conn.iterdump())
        self.assertNotIn(SECRET, dump + response.body.decode())

    def test_environment_secret_only_signs_for_localhost(self) -> None:
        upstream, url = self.upstream()
        with mock.patch.dict(os.environ, {"TAPHOOK_STRIPE_SECRET": SECRET}):
            box = self.taphook(forward=url)
            request_id = self.capture_stripe(box)
            self.assertTrue(self.detail(box, request_id)["signer"]["auto"])
            self.assertEqual(self.replay(box, request_id, {"sign": True}).status, 200)
            self.assertIn("v1=", dict(upstream.received[-1].headers)["Stripe-Signature"])
            self.assertNotIn("old", dict(upstream.received[-1].headers)["Stripe-Signature"])
            remote = self.replay(box, request_id, {
                "sign": True, "target_url": "http://example.invalid/x"})
            self.assertEqual(remote.status, 400)
            info = self.call(box, "GET", API + "/info")
            self.assertEqual(info.json()["signing"], ["stripe"])
            self.assertNotIn(SECRET.encode(), info.body)

    def test_imported_requests_are_never_signed_with_the_saved_secret(self) -> None:
        upstream, url = self.upstream()
        with mock.patch.dict(os.environ, {"TAPHOOK_STRIPE_SECRET": SECRET}):
            source = self.taphook(forward=url)
            self.capture_stripe(source)
            data = self.export(source)
            box = self.taphook(forward=url)
            self.assertEqual(self.load(box, data), 200)
            request_id = self.listing(box)[0]["id"]
            self.assertFalse(self.detail(box, request_id)["signer"]["auto"])
            sent_before = len(upstream.received)
            refused = self.replay(box, request_id, {"sign": True})
            self.assertEqual(refused.status, 400)
            self.assertIn("imported", refused.json()["error"])
            self.assertEqual(len(upstream.received), sent_before)  # Nothing was sent.
            # A plain replay does not launder the flag either.
            plain = self.replay(box, request_id).json()
            self.assertTrue(plain["request"]["imported"])
            self.assertEqual(self.replay(box, plain["id"], {"sign": True}).status, 400)
            # Typing the secret for this one replay is still allowed.
            typed = self.replay(box, request_id, {"sign": {"provider": "stripe",
                                                         "secret": "typed"}})
            self.assertEqual(typed.status, 200)
            self.assertNotIn(SECRET, dict(upstream.received[-1].headers)["Stripe-Signature"])
        # Requests captured here still sign automatically, for local targets.
        with mock.patch.dict(os.environ, {"TAPHOOK_STRIPE_SECRET": SECRET}):
            fresh = self.taphook(forward=url)
            fresh_id = self.capture_stripe(fresh)
            self.assertEqual(self.replay(fresh, fresh_id, {"sign": True}).status, 200)

    def test_standard_webhooks_edit_gets_a_new_message_id(self) -> None:
        upstream, url = self.upstream()
        box = self.taphook(forward=url)
        secret = "whsec_" + base64.b64encode(b"k" * 24).decode()
        self.call(box, "POST", "/hook", b'{"a":1}', {
            "webhook-id": "msg_original", "webhook-timestamp": "1", "webhook-signature": "v1,x"})
        request_id = str(self.listing(box)[0]["id"])
        sign = {"provider": "standard", "secret": secret}

        def sent_id() -> str:
            return dict(upstream.received[-1].headers)["webhook-id"]

        self.assertEqual(self.replay(box, request_id, {"sign": sign}).status, 200)
        self.assertEqual(sent_id(), "msg_original")  # Same event, same id.
        self.assertEqual(self.replay(box, request_id, {"sign": sign, "body": '{"a":2}'}).status,
                         200)
        edited = sent_id()
        self.assertNotEqual(edited, "msg_original")
        self.assertRegex(edited, r"^msg_[0-9a-f]{32}$")
        sent = dict(upstream.received[-1].headers)
        message = f"{edited}.{sent['webhook-timestamp']}.".encode() + b'{"a":2}'
        expected = base64.b64encode(
            hmac.new(b"k" * 24, message, hashlib.sha256).digest()).decode()
        self.assertEqual(sent["webhook-signature"], "v1," + expected)

    def test_signing_errors(self) -> None:
        box = self.taphook()
        request_id = self.capture_stripe(box)
        target = {"target_url": "http://127.0.0.1:9/"}
        options: tuple[Any, ...] = (True, "yes", {"provider": "nope", "secret": "x"},
                                    {"provider": [1]}, {"secret": 5}, {"extra": 1})
        with mock.patch.dict(os.environ, {}, clear=True):
            for option in options:
                with self.subTest(option=option):
                    response = self.replay(box, request_id, {**target, "sign": option})
                    self.assertEqual(response.status, 400)


class ReplyTests(TaphookTestCase):
    def put(self, box: TaphookServer, options: object) -> int:
        return self.call(box, "PUT", API + "/reply", json.dumps(options).encode()).status

    def test_custom_reply_and_reset(self) -> None:
        box = self.taphook()
        self.assertEqual(self.put(box, {"status": 503, "body": "later",
                                        "content_type": "text/plain", "delay": 0.05}), 200)
        response = self.call(box, "POST", "/hook", b"x")
        self.assertEqual((response.status, response.body), (503, b"later"))
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        item = self.listing(box)[0]
        self.assertEqual((item["status"], item["forward_status"]), (503, None))
        stats = self.call(box, "GET", API + "/stats").json()
        self.assertEqual((stats["failed"], stats["latency"]["count"]), (1, 0))
        self.assertEqual(self.call(box, "DELETE", API + "/reply").status, 200)
        self.assertEqual(self.call(box, "POST", "/hook").status, 200)

    def test_rejects_bad_settings_and_other_origins(self) -> None:
        box = self.taphook()
        for options in ({"status": 99}, {"status": "500"}, {"delay": 31}, {"delay": -1},
                        {"content_type": "a\r\nSet-Cookie: x"}, {"body": "x" * 70000},
                        {"unknown": 1}, [1]):
            with self.subTest(options=str(options)[:40]):
                self.assertEqual(self.put(box, options), 400)
        evil = self.call(box, "PUT", API + "/reply", b"{}", {"Origin": "http://evil.example"})
        self.assertEqual(evil.status, 403)

    def test_browser_navigations_are_sandboxed(self) -> None:
        _, url = self.upstream()
        for box in (self.taphook(), self.taphook(forward=url)):
            plain = self.call(box, "GET", "/page")
            self.assertNotIn("Content-Security-Policy", plain.headers)
            page = self.call(box, "GET", "/page", headers={"Sec-Fetch-Dest": "document"})
            if box.config.forward or box.reply:
                self.assertIn("sandbox", page.headers["Content-Security-Policy"])
        box = self.taphook()
        self.put(box, {"content_type": "text/html", "body": "<script>1</script>"})
        page = self.call(box, "GET", "/p", headers={"Sec-Fetch-Dest": "iframe"})
        self.assertNotIn("allow-same-origin", page.headers["Content-Security-Policy"])


class TransferTests(TaphookTestCase):
    def test_redaction_covers_session_style_names_and_path_tokens(self) -> None:
        box = self.taphook()
        names = ["X-Session-Id", "X-JWT", "X-Pwd", "X-Credentials", "X-Csrf-Token",
                 "Proxy-Authorization", "X-Auth-Sid"]
        keep = {"Content-Type": "application/json", "X-Request-Id": "r-123",
                "User-Agent": "tests", "X-Forwarded-Proto": "https"}
        headers = {name: "hunter2" for name in names} | keep
        query = "&".join(f"{n}=hunter2" for n in ("session", "jwt", "pwd", "credential", "sid"))
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"
        for path in ("/hooks/token/hunter2/events", f"/hooks/{jwt}",
                     "/hooks/sk_live_abcdefgh12345678", "/orders/8f14e45f-ceea-467f-a8d5"):
            self.call(box, "POST", f"{path}?{query}&page=2", b"{}", headers)
        data = self.export(box)
        text = json.dumps(data)
        self.assertNotIn("hunter2", text)
        self.assertNotIn(jwt, text)
        self.assertNotIn("sk_live_abcdefgh12345678", text)
        paths = sorted(r["path"] for r in data["requests"])
        self.assertEqual(paths, [
            "/hooks/[redacted]", "/hooks/[redacted]", "/hooks/token/[redacted]/events",
            "/orders/8f14e45f-ceea-467f-a8d5"])
        for item in data["requests"]:
            sent = dict(item["headers"])
            self.assertTrue(all(sent[n] == "[redacted]" for n in names), sent)
            self.assertEqual({k: sent[k] for k in keep}, keep)
            self.assertIn("page=2", item["query_string"])
        # The unredacted export still has everything, and redacted files re-import.
        self.assertIn(jwt, json.dumps(self.export(box, "?redact=0")))
        self.assertEqual(self.load(self.taphook(), data), 200)

    def test_round_trip_redacts_secrets(self) -> None:
        box = self.taphook()
        self.call(box, "POST", "/a?token=hunter2&page=2", b"\x00\xff", {
            "Authorization": "Bearer hunter2", "Cookie": "s=hunter2",
            "X-Api-Key": "hunter2", "Stripe-Signature": "hunter2", "X-Keep": "yes"})
        data = self.export(box)
        self.assertNotIn("hunter2", json.dumps(data))
        self.assertIn("hunter2", json.dumps(self.export(box, "?redact=0")))

        other = self.taphook()
        self.assertEqual(self.load(other, data), 200)
        item = self.listing(other)[0]
        self.assertEqual((item["path"], item["imported"], item["size"]), ("/a", True, 2))
        stored = self.detail(other, item["id"])
        self.assertEqual(base64.b64decode(stored["body"]["base64"]), b"\x00\xff")
        self.assertIn(["X-Keep", "yes"], stored["headers"])
        self.assertIsNone(stored["upstream"])

        upstream, url = self.upstream()
        self.assertEqual(self.replay(other, item["id"], {"target_url": url}).status, 200)
        sent = dict(upstream.received[0].headers)
        self.assertNotIn("Authorization", sent)  # Placeholders are not sent.
        self.assertEqual(sent["X-Keep"], "yes")

    def test_hostile_files_are_rejected_completely(self) -> None:
        box = self.taphook()
        good = {"method": "POST", "path": "/ok", "timestamp": "2026-01-01T00:00:00+00:00"}
        bad: tuple[dict[str, Any], ...] = (
            {"path": "http://evil"}, {"path": "/_taphook/api"}, {"path": "/a b"},
            {"method": "GE T"}, {"headers": [["X", "a\r\nb"]]}, {"headers": {"a": "b"}},
            {"body_base64": "!!!"}, {"body_base64": 5}, {"timestamp": "yesterday"},
            {"timestamp": "2026-01-01T00:00:00"}, {"status": "200"}, {"query_string": "a#b"})
        for change in bad:
            with self.subTest(change=change):
                data = {"format": "taphook", "version": 1,
                        "requests": [good, {**good, **change}]}
                self.assertEqual(self.load(box, data), 400)
        wrong: tuple[object, ...] = ([], {}, {"format": "taphook", "version": 2, "requests": []})
        for document in wrong:
            self.assertEqual(self.load(box, document), 400)
        self.assertEqual(self.call(box, "POST", API + "/import", b"[" * 100000).status, 400)
        self.assertEqual(self.listing(box), [])

    def test_upstream_url_in_a_file_is_ignored(self) -> None:
        box = self.taphook()
        self.load(box, {"format": "taphook", "version": 1, "requests": [{
            "method": "GET", "path": "/x", "forward_url": "http://evil.example/",
            "timestamp": "2026-01-01T00:00:00+00:00"}]})
        self.assertIsNone(self.detail(box, self.listing(box)[0]["id"])["replay_url"])


class BrowserAccessTests(TaphookTestCase):
    def test_other_sites_cannot_trigger_downloads(self) -> None:
        box = self.taphook()
        for site, status in (("cross-site", 403), ("same-site", 403),
                             ("same-origin", 200), ("none", 200)):
            headers = {"Sec-Fetch-Site": site}
            self.assertEqual(self.call(box, "GET", API + "/export?redact=0",
                                       headers=headers).status, status, site)
        # Following a link to the dashboard itself is harmless.
        self.assertEqual(self.call(box, "GET", "/_taphook",
                                   headers={"Sec-Fetch-Site": "cross-site"}).status, 200)


class CompressionTests(TaphookTestCase):
    def test_gzip_is_readable_searchable_and_editable(self) -> None:
        upstream, url = self.upstream()
        box = self.taphook()
        packed = gzip.compress(b'{"needle":true}')
        request_id = self.call(box, "POST", "/z", packed,
                               {"Content-Encoding": "gzip"}).json()["id"]
        body = self.detail(box, request_id)["body"]
        self.assertEqual(body["decoded"]["text"], '{"needle":true}')
        self.assertEqual(base64.b64decode(body["base64"]), packed)
        self.assertEqual(len(self.listing(box, "?q=needle")), 1)

        self.replay(box, request_id, {"target_url": url})
        self.assertEqual(upstream.received[-1].body, packed)
        self.replay(box, request_id, {"target_url": url, "body": "plain"})
        self.assertEqual(upstream.received[-1].body, b"plain")
        self.assertNotIn("Content-Encoding", dict(upstream.received[-1].headers))

    def test_deflate_bombs_and_garbage(self) -> None:
        self.assertEqual(decode_body([("Content-Encoding", "deflate")], zlib.compress(b"hi")),
                         ("deflate", b"hi"))
        header = [("Content-Encoding", "gzip")]
        self.assertIsNone(decode_body(header, b"not gzip"))
        self.assertIsNone(decode_body(header, gzip.compress(bytes(MAX_DECODED_BYTES + 1))))
        self.assertIsNone(decode_body([], b"plain"))


class SafetyTests(unittest.TestCase):
    def test_loopback_detection(self) -> None:
        for host in ("localhost", "app.localhost", "127.0.0.1", "127.8.8.8", "::1",
                     "::ffff:127.0.0.1"):
            self.assertTrue(is_loopback(host), host)
        for host in ("0.0.0.0", "192.168.1.5", "example.com", "localhost.evil.com", ""):
            self.assertFalse(is_loopback(host), host)

    def test_old_database_is_upgraded(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "old.db"
            old = sqlite3.connect(path)
            old.execute(
                "CREATE TABLE requests (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT, "
                "timestamp TEXT, method TEXT, path TEXT, query_string TEXT, "
                "headers_json TEXT, body_b64 TEXT, content_type TEXT, forward_url TEXT, "
                "forward_status INTEGER, forward_headers_json TEXT, forward_body_b64 TEXT, "
                "duration_ms REAL, is_replay INTEGER)")
            old.execute("INSERT INTO requests VALUES (1,'a','2026-01-01T00:00:00+00:00',"
                        "'GET','/old','','[]','','',NULL,NULL,NULL,NULL,1.0,0)")
            old.commit()
            old.close()
            store = RequestStore(path)
            record = store.get("a")
            store.close()
        assert record is not None
        self.assertEqual((record.path, record.imported), ("/old", False))

    def test_reply_flags(self) -> None:
        for argv in (["--reply-status", "99"],
                     ["--reply-status", "500", "--forward", "http://localhost:3000"]):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    main(argv)


if __name__ == "__main__":
    unittest.main()
