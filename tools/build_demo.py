"""Build the no-install demo: the real dashboard and API running in the browser.

Usage: python tools/build_demo.py [output-directory]

The page is the dashboard taphook serves, with ``fetch`` pointed at taphook's own Python
code running in WebAssembly (Pyodide). Captured requests live in the page and vanish on reload.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from taphook.ui import DASHBOARD_HTML  # noqa: E402

PYODIDE = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/"

# Answers the dashboard's API calls with the Python package, and nothing else.
LOADER = """<script src="__CDN__pyodide.js"></script>
<script>
(() => {
  const realFetch = window.fetch.bind(window);
  const fail = (error) => {
    const box = document.getElementById("demo-status");
    if (box) box.textContent = "The demo could not start: " + error.message;
  };
  const ready = (async () => {
    const python = await loadPyodide({indexURL: "__CDN__"});
    const bundle = await realFetch("taphook-demo.zip");
    if (!bundle.ok) throw new Error("could not load taphook-demo.zip");
    python.unpackArchive(await bundle.arrayBuffer(), "zip");
    const call = python.pyimport("taphook_demo").browser_call;
    document.documentElement.classList.add("demo-ready");
    return call;
  })();
  ready.catch(fail);
  window.fetch = async (input, init = {}) => {
    const request = typeof input === "string" || input instanceof URL ? null : input;
    const url = new URL(request ? request.url : String(input), location.href);
    if (!/^\\/(_taphook\\/api\\/|webhooks\\/)/.test(url.pathname)) return realFetch(input, init);
    const call = await ready;
    const method = (init.method || (request && request.method) || "GET").toUpperCase();
    const headers = {};
    new Headers(init.headers || (request && request.headers) || {})
      .forEach((value, name) => { headers[name] = value; });
    const body = init.body == null ? "" : typeof init.body === "string"
      ? init.body : await new Response(init.body).text();
    const reply = JSON.parse(
      call(method, url.pathname + url.search, JSON.stringify(headers), body));
    const bytes = Uint8Array.from(atob(reply.body), (c) => c.charCodeAt(0));
    return new Response([204, 304].includes(reply.status) ? null : bytes,
                        {status: reply.status, headers: reply.headers});
  };
})();
</script>
""".replace("__CDN__", PYODIDE)

NOTICE = """<style>
#demo-status{position:fixed;inset:0;z-index:50;display:grid;place-content:center;gap:10px;
  text-align:center;background:#130d16;color:#fbeaf4;font:600 18px/1.4 system-ui,sans-serif;
  transition:opacity .35s}
#demo-status small{font:400 14px/1.4 system-ui,sans-serif;color:#c9a9bd}
.demo-ready #demo-status{opacity:0;pointer-events:none}
#demo-note{position:fixed;right:14px;bottom:14px;z-index:40;max-width:min(360px,calc(100vw - 28px));
  padding:10px 14px;border-radius:12px;background:#17121f;color:#f6d8e8;border:1px solid #ff7ac655;
  font:13px/1.45 system-ui,sans-serif;box-shadow:0 8px 30px #0006}
#demo-note a{color:#ff9bd2}
#demo-note code{font-family:ui-monospace,Menlo,Consolas,monospace;color:#fff}
</style>
<div id="demo-status" role="status">Starting taphook in your browser&hellip;
<small>This is the real code, running locally. The first load takes a few seconds.</small></div>
<div id="demo-note"><strong>Live demo.</strong> Sample data, running entirely in your browser:
nothing is sent anywhere. Install the real thing with <code>pipx install taphook</code>
&middot; <a href="https://github.com/jreami/taphook">GitHub</a></div>
"""


def build(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    page = DASHBOARD_HTML
    for marker in ("<script>", "</body>"):
        if marker not in page:
            raise SystemExit(f"the dashboard page has no {marker} to hook into")
    page = page.replace("<script>", LOADER + "<script>", 1)
    page = page.replace("</body>", NOTICE + "</body>", 1)
    (out / "index.html").write_text(page, encoding="utf-8")
    with zipfile.ZipFile(out / "taphook-demo.zip", "w", zipfile.ZIP_DEFLATED) as bundle:
        for module in sorted((ROOT / "taphook").glob("*.py")):
            bundle.write(module, f"taphook/{module.name}")
        for asset in sorted((ROOT / "taphook" / "web").iterdir()):
            bundle.write(asset, f"taphook/web/{asset.name}")
        bundle.write(ROOT / "tools" / "demo_backend.py", "taphook_demo.py")
    (out / ".nojekyll").write_text("", encoding="utf-8")


if __name__ == "__main__":
    build(Path(sys.argv[1] if len(sys.argv) > 1 else "site"))
