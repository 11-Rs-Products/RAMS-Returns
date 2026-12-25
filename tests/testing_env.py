"""Import this before any RAMS module in a test: it keeps tests away from the real database."""
import atexit
import os
import shutil
import tempfile

_folder = tempfile.mkdtemp(prefix="rams-tests-")
atexit.register(shutil.rmtree, _folder, True)
os.environ["RAMS_REMINDERS"] = "off"
os.environ["DATABASE_PATH"] = os.path.join(_folder, "default.db")

from rams.db import init_db

init_db()
