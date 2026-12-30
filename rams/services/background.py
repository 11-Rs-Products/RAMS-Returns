"""Small jobs that run while RAMS is running, for every student in turn: reminders and keeping other places up to date.

Each job first checks its own database whether there is anything to do, so an idle round costs almost nothing.
Reading online calendars is slower and has a thread of its own, in calendar_sync.py.
"""
from __future__ import annotations

import logging
import os
import threading
import time

from rams import accounts
from rams.db import init_db
from rams.services import google_calendar, phone, reminders, shared_teams

logger = logging.getLogger(__name__)
EVERY_SECONDS = 30
JOBS = (reminders.check, phone.sync, google_calendar.sync_if_needed, shared_teams.share_free_time)
_started = threading.Lock()


def run_once() -> None:
    for student in accounts.everyone():
        with accounts.acting_as(student):
            for job in (init_db, *JOBS):  # init_db: the student may not have been here since the last update
                try:
                    job()
                except Exception as exc:  # the type only: a message could contain something private
                    logger.error("%s.%s failed (%s)", job.__module__, job.__name__, type(exc).__name__)


def _loop() -> None:
    while True:
        run_once()
        time.sleep(EVERY_SECONDS)


def start() -> None:
    """Starts the background jobs once per running app."""
    if os.getenv("RAMS_BACKGROUND", "on").strip().lower() != "off" and _started.acquire(blocking=False):
        threading.Thread(target=_loop, name="rams-background", daemon=True).start()
