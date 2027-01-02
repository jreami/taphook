"""The logo is embedded in the package, so it has to stay a valid image."""

from __future__ import annotations

import base64
import struct
import unittest

from taphook import logo
from taphook.ui import DASHBOARD_HTML

PNG = b"\x89PNG\r\n\x1a\n"


def png_size(uri: str) -> tuple[int, int]:
    prefix = "data:image/png;base64,"
    assert uri.startswith(prefix)
    data = base64.b64decode(uri[len(prefix):], validate=True)
    assert data.startswith(PNG)
    width, height = struct.unpack(">II", data[16:24])
    return width, height


class LogoTests(unittest.TestCase):
    def test_embedded_images_have_the_expected_sizes(self) -> None:
        self.assertEqual(png_size(logo.MARK), (96, 96))
        self.assertEqual(png_size(logo.ICON), (48, 48))

    def test_the_dashboard_uses_the_logo_everywhere_it_is_shown(self) -> None:
        self.assertNotIn("__MARK__", DASHBOARD_HTML)
        self.assertNotIn("__ICON__", DASHBOARD_HTML)
        self.assertIn(f'<link rel="icon" href="{logo.ICON}">', DASHBOARD_HTML)
        self.assertIn(f'<img src="{logo.MARK}" alt="" width="28" height="28">', DASHBOARD_HTML)
        # The empty screen shows it large.
        self.assertIn(f'src: "{logo.MARK}"', DASHBOARD_HTML)


if __name__ == "__main__":
    unittest.main()
