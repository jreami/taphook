#!/bin/bash
# Double-click to start taphook on macOS.
cd "$(dirname "$0")" || exit 1

pause() { read -r -p "Press Return to close this window. " _; }

if [ ! -f taphook/__main__.py ]; then
  echo "Keep this file in the folder that contains the 'taphook' folder."
  pause; exit 1
fi

for python in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$python" >/dev/null 2>&1 &&
     "$python" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
    # Open the dashboard once the server has had a moment to start.
    (sleep 1.5; open "http://127.0.0.1:4040/_taphook") >/dev/null 2>&1 &
    "$python" -m taphook "$@"
    pause; exit 0
  fi
done

echo "taphook needs Python 3.10 or newer. Get it from https://www.python.org/downloads/"
pause
exit 1
