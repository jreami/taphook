"""The browser demo: the page builds, and its backend answers like the real server."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"

# Runs in its own process, because the backend patches the replay code for the whole process.
PROBE = """
import base64, json, sys
sys.path[:0] = sys.argv[1:3]
import demo_backend as demo

def call(method, url, headers=None, body=""):
    reply = json.loads(demo.browser_call(method, url, json.dumps(headers or {}), body))
    return reply["status"], json.loads(base64.b64decode(reply["body"]) or "null")

status, listing = call("GET", "/_taphook/api/requests")
first = listing["requests"][0]["id"]
failed = next(r["id"] for r in listing["requests"] if r["status"] >= 500)
JSON = {"content-type": "application/json"}
replayed = call("POST", "/_taphook/api/replay/" + failed, JSON, "{}")
refused = call("POST", "/_taphook/api/replay/" + failed, JSON,
               json.dumps({"target_url": "http://example.com/hook"}))
captured = call("POST", "/webhooks/test", {"content-type": "application/json"}, "{}")
print(json.dumps({
    "count": len(listing["requests"]),
    "list": status,
    "detail": call("GET", "/_taphook/api/requests/" + first)[0],
    "replay": replayed[0],
    "refused": refused[0],
    "captured": captured[1]["status"],
    "unknown": call("GET", "/_taphook/api/nope")[0],
    "stats": call("GET", "/_taphook/api/stats?window=all")[1]["total"],
}))
"""


@unittest.skipUnless(TOOLS.is_dir(), "the demo tools are not part of this distribution")
class DemoTests(unittest.TestCase):
    def test_the_page_and_bundle_are_built(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run([sys.executable, str(TOOLS / "build_demo.py"), folder], check=True,
                           capture_output=True, timeout=60)
            out = Path(folder)
            page = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("loadPyodide", page)
            self.assertIn("Live demo", page)
            self.assertNotIn("__MARK__", page)
            with zipfile.ZipFile(out / "taphook-demo.zip") as bundle:
                names = set(bundle.namelist())
            for name in ("taphook/api.py", "taphook/web/index.html", "taphook_demo.py"):
                self.assertIn(name, names)
            self.assertIn("taphook/cli.py", names)

    def test_the_backend_answers_like_the_server(self) -> None:
        result = subprocess.run([sys.executable, "-I", "-c", PROBE, str(TOOLS), str(ROOT)],
                                cwd=ROOT, capture_output=True, text=True, timeout=60,
                                check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        answers = json.loads(result.stdout)
        self.assertEqual(answers, {"count": 10, "list": 200, "detail": 200, "replay": 200,
                                   "refused": 502, "captured": "captured", "unknown": 404,
                                   "stats": 13})


if __name__ == "__main__":
    unittest.main()
