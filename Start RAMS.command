#!/bin/bash
# Double-click to start RAMS on a Mac.
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null; then
  echo "RAMS needs Python. Get it from https://www.python.org/downloads/ and try again."
else
  python3 start.py && exit 0
fi
read -r -p "Press Return to close this window. "
