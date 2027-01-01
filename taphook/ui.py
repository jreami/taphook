"""The self-contained web dashboard served at ``/_taphook``.

The source lives in ``taphook/web``. It is joined into a single page at import
time, so the browser makes one request and nothing is loaded from elsewhere.
"""

from __future__ import annotations

from pathlib import Path

from taphook.logo import ICON, MARK

_WEB = Path(__file__).parent / "web"
# Order matters: later files use what earlier ones define.
_SCRIPTS = ("core", "list", "format", "inspector", "replay", "views", "analytics",
            "help", "compare", "transfer", "main")


def _read(name: str) -> str:
    return (_WEB / name).read_text(encoding="utf-8")


def build_page() -> str:
    script = "\n".join(_read(f"{name}.js") for name in _SCRIPTS)
    return (_read("index.html")
            .replace("/*{styles}*/", _read("styles.css"))
            .replace("/*{script}*/", script)
            .replace("__MARK__", MARK)
            .replace("__ICON__", ICON))


DASHBOARD_HTML: str = build_page()
