"""Starts RAMS on your own computer. The first time, it also installs what RAMS needs, into the .venv folder here.

Double-click "Start RAMS.command" on a Mac or "Start RAMS.bat" on Windows, or run: python3 start.py
"""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV = HERE / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
NEEDS = HERE / "requirements.txt"
INSTALLED = VENV / "rams-installed"  # what was installed last time


def prepare() -> None:
    if not PYTHON.exists():
        print("Setting up RAMS. This happens once and takes a few minutes.")
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
    wanted = hashlib.sha256(NEEDS.read_bytes()).hexdigest()
    if not INSTALLED.exists() or INSTALLED.read_text() != wanted:
        print("Installing what RAMS needs...")
        subprocess.run([str(PYTHON), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", str(NEEDS)], check=True)
        INSTALLED.write_text(wanted)


def main() -> int:
    if sys.version_info < (3, 9):
        print("RAMS needs Python 3.9 or newer. Get it from https://www.python.org/downloads/ and try again.")
        return 1
    try:
        prepare()
    except (subprocess.CalledProcessError, OSError) as exc:
        print("RAMS could not be set up. Check your internet connection and try again.\n" + str(exc))
        return 1
    print("RAMS is opening in your browser. Keep this window open while you use it, and close it to stop.")
    try:
        return subprocess.run([str(PYTHON), "-m", "streamlit", "run", "app.py"], cwd=str(HERE)).returncode
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
