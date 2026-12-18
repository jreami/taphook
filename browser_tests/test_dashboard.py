"""Drive the dashboard in a real browser.

Needs Playwright, which is a development tool only:

    pip install playwright && playwright install chromium firefox webkit
    python -m unittest discover -v -s browser_tests -t .

Set ``BROWSER`` to ``chromium`` (default), ``firefox`` or ``webkit`` (Safari).
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from taphook.server import TaphookServer
from tests.test_streams import RawCase

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None  # type: ignore[assignment]

BROWSER = os.environ.get("BROWSER", "chromium")
JSON = {"Content-Type": "application/json"}


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class DashboardTests(RawCase):
    playwright: Any
    browser: Any

    @classmethod
    def setUpClass(cls) -> None:
        cls.playwright = sync_playwright().start()
        cls.browser = getattr(cls.playwright, BROWSER).launch()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.playwright.stop()

    def open(self, box: TaphookServer, width: int = 1280, **options: Any) -> Any:
        context = self.browser.new_context(viewport={"width": width, "height": 800},
                                           accept_downloads=True, **options)
        self.addCleanup(context.close)
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def collect(message: Any) -> None:
            if message.type == "error":
                errors.append(message.text)

        page.on("console", collect)
        # Runs before the context closes, because cleanups are last in, first out.
        self.addCleanup(lambda: self.assertEqual(errors, [], "errors in the browser"))
        page.goto(f"http://localhost:{box.server_port}/_taphook")
        return page

    def seed(self, box: TaphookServer, path: str = "/orders", body: bytes = b'{"id": 7}') -> None:
        self.call(box, "POST", path, body, JSON)

    def row(self, page: Any, text: str) -> Any:
        return page.locator("#list .row", has_text=text).first

    def test_send_inspect_and_replay(self) -> None:
        _, url = self.upstream()
        box = self.taphook(url)
        page = self.open(box)
        page.click("#test")
        expect(page.locator(".title")).to_contain_text("/webhooks/test")
        expect(page.locator("#content")).to_contain_text("test.ping")
        page.click("#replay")
        expect(page.locator("#toast")).to_contain_text("Replayed: 201")
        expect(page.locator("#list .row")).to_have_count(2)
        for name in ("headers", "upstream", "export"):
            page.click(f"[data-tab={name}]")
            expect(page.locator("#content")).not_to_be_empty()
        expect(page.locator("#curl")).to_contain_text("curl")

    def test_captured_markup_is_shown_as_text(self) -> None:
        box = self.taphook()
        self.seed(box, "/<img/src=x/onerror=alert(1)>", b"<script>window.pwned = 1</script>")
        page = self.open(box)
        page.locator("#list .row").click()
        expect(page.locator("#content")).to_contain_text("<script>window.pwned = 1</script>")
        self.assertIsNone(page.evaluate("window.pwned"))

    def test_edit_and_resign(self) -> None:
        upstream, url = self.upstream()
        box = self.taphook(url)
        self.call(box, "POST", "/stripe", b'{"a":1}', {"Stripe-Signature": "t=1,v1=old"})
        page = self.open(box)
        self.row(page, "/stripe").click()
        page.click("#edit")
        expect(page.locator("#eSign option")).to_have_count(11)
        page.fill("#eBody", '{"a":2}')
        page.select_option("#eSign", "stripe")
        page.fill("#eSecret", "whsec_browser")
        page.click("#eSend")
        expect(page.locator("#toast")).to_contain_text("Replayed")
        self.assertEqual(upstream.received[-1].body, b'{"a":2}')
        signature = dict(upstream.received[-1].headers)["Stripe-Signature"]
        self.assertRegex(signature, r"^t=\d{10},v1=[0-9a-f]{64}$")

    def test_night_mode_is_remembered(self) -> None:
        page = self.open(self.taphook(), color_scheme="light")
        switch = page.get_by_role("switch", name="Night mode")
        expect(switch).to_have_attribute("aria-checked", "false")
        switch.click()
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        page.reload()
        expect(switch).to_have_attribute("aria-checked", "true")
        page.keyboard.press("t")
        expect(page.locator("html")).to_have_attribute("data-theme", "light")

    def test_views_search_and_shortcuts(self) -> None:
        box = self.taphook()
        self.seed(box, "/alpha")
        self.seed(box, "/beta")
        page = self.open(box)
        page.fill("#search", "alpha")
        expect(page.locator("#list .row")).to_have_count(1)
        page.fill("#search", "")
        page.locator("#search").blur()
        page.keyboard.press("2")
        expect(page.locator("#analytics")).to_contain_text("Success rate", ignore_case=True)
        page.keyboard.press("3")
        expect(page.locator("#help")).to_contain_text("How to use taphook")
        page.keyboard.press("1")
        page.keyboard.press("j")
        expect(page.locator(".title")).to_be_visible()

    def test_compare_export_import_and_replies(self) -> None:
        box = self.taphook()
        self.seed(box, "/one", b'{"n": 1}')
        self.seed(box, "/two", b'{"n": 2}')
        page = self.open(box)
        self.row(page, "/one").click()
        page.click("#compare")
        self.row(page, "/two").click()
        expect(page.locator("#inspector")).to_contain_text('"n": 2')

        page.click("#export")
        with page.expect_download() as download:
            page.click("#xSave")
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "requests.json"
            download.value.save_as(saved)
            page.set_input_files("#file", str(saved))
            expect(page.locator("#list .row")).to_have_count(4)

        page.click("#replies")
        page.fill("#rStatus", "503")
        page.click("#rSave")
        expect(page.locator("#reply")).to_be_hidden()
        self.assertEqual(self.call(box, "POST", "/x").status, 503)

    def test_websocket_messages_update_live(self) -> None:
        _, url = self.raw_upstream()
        box = self.taphook(url)
        page = self.open(box)
        # The browser connects through taphook, exactly as an application would.
        page.evaluate("""() => {
            window.socket = new WebSocket("ws://" + location.host + "/live");
        }""")
        self.row(page, "/live").click()
        expect(page.locator(".streaming")).to_have_text("Connected")
        expect(page.locator("#replay")).to_have_count(0)
        page.click("[data-tab=upstream]")
        expect(page.locator(".messages")).to_contain_text("welcome")
        page.evaluate("window.socket.send('from the browser')")
        expect(page.locator(".messages li.client")).to_contain_text("from the browser")
        page.evaluate("window.socket.close()")
        expect(page.locator(".streaming")).to_have_count(0)

    def test_phone_layout_has_no_sideways_scroll(self) -> None:
        box = self.taphook()
        self.seed(box, "/a/very/long/path/" + "x" * 120)
        page = self.open(box, width=390)
        page.locator("#list .row").click()
        expect(page.locator(".title")).to_be_visible()
        self.assertFalse(page.evaluate(
            "document.documentElement.scrollWidth > document.documentElement.clientWidth"))
        page.get_by_role("button", name=re.compile("Back to requests")).click()
        expect(page.locator("#list .row")).to_be_visible()


del RawCase  # Only the dashboard tests should be collected from this module.

if __name__ == "__main__":
    unittest.main()
