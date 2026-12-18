"""Allow ``python -m taphook``."""

import sys

if sys.version_info < (3, 10):  # noqa: UP036 - friendly message for old Python
    raise SystemExit("taphook needs Python 3.10 or newer. Get it from https://www.python.org/downloads/")

from taphook.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
