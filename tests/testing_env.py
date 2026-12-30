"""Import this before any RAMS module in a test: it keeps tests away from the real database."""
import atexit
import os
import shutil
import tempfile

_folder = tempfile.mkdtemp(prefix="rams-tests-")
atexit.register(shutil.rmtree, _folder, True)
os.environ["RAMS_MODE"] = ""
os.environ["RAMS_BACKGROUND"] = "off"
for name in ("PHONE_CHANNEL", "GOOGLE_CALENDAR_ACCESS", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "NTFY_SERVER"):
    os.environ[name] = ""  # never the student's real connections
os.environ["RAMS_CALENDAR_SYNC"] = "off"
os.environ["CALENDAR_ICS_URL"] = ""  # set, so .env cannot supply the real one
os.environ["DATABASE_PATH"] = os.path.join(_folder, "default.db")

from rams.db import init_db

init_db()

from pathlib import Path

from rams import accounts

accounts.ENV_FILE = Path(_folder) / ".env"  # never the real file
