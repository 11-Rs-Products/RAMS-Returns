"""Desktop notifications: a study session is about to start, or something is due.

A background thread checks twice a minute while RAMS is running. Each reminder is recorded
before it is sent, so several open windows or a restart never repeat it.
"""
from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from rams import accounts
from rams.db import get_db
from rams.services.pipeline import get_pipeline
from rams.services.planning import get_plan_covering
from rams.services.settings import get_settings
from rams.services.tasks import list_tasks
from rams.timeutil import due_day_and_cutoff, now_local

logger = logging.getLogger(__name__)
MORNING = 8  # daily summary, not before this hour
_started = threading.Lock()


def due_reminders(now: Optional[datetime] = None, lead_minutes: int = 10, db_path=None) -> List[Dict[str, str]]:
    """What the student should be told at this moment. Pure reading; sends nothing."""
    now = now or now_local()
    today = now.date().isoformat()
    found = []
    plan = get_plan_covering(today, db_path=db_path)
    if plan and plan["status"] == "active":
        for s in plan["sessions"]:
            if s["date"] != today or s["status"] != "scheduled":
                continue
            wait = int(s["start_time"][:2]) * 60 + int(s["start_time"][3:]) - (now.hour * 60 + now.minute)
            if 0 <= wait <= lead_minutes:
                found.append({"key": f"session:{s['id']}:{today}:{s['start_time']}", "title": s.get("task_title") or "Study session",
                              "body": f"{'Starts now' if wait == 0 else f'Starts in {wait} min'}, until {s['end_time']}."})
    if now.hour >= MORNING:
        lines = _summary(now, db_path)
        if lines:
            found.append({"key": f"day:{today}", "title": "Coming up", "body": " ".join(lines)})
    return found


def _summary(now: datetime, db_path) -> List[str]:
    today, tomorrow = now.date(), now.date() + timedelta(days=1)
    due: Dict[str, List[str]] = {"Due today": [], "Due tomorrow": []}
    for t in list_tasks(status="all", limit=1000, db_path=db_path):
        day, _ = due_day_and_cutoff(t["due_at"], now.tzinfo) if t["due_at"] else (None, 0)
        if t["status"] != "completed" and day in (today, tomorrow):
            due["Due today" if day == today else "Due tomorrow"].append(t["title"])
    closing = [p["title"] for p in get_pipeline(db_path) if p["stage"] in ("interested", "evaluating") and p["registration_deadline"]
               and today.isoformat() <= p["registration_deadline"][:10] <= (today + timedelta(days=2)).isoformat()]
    due["Closing soon"] = closing
    return [f"{label}: {', '.join(names[:3])}{f' and {len(names) - 3} more' if len(names) > 3 else ''}." for label, names in due.items() if names]


def _claim(key: str, db_path=None) -> bool:
    with get_db(db_path) as conn:
        return conn.execute("INSERT OR IGNORE INTO reminders_sent (key) VALUES (?);", (key,)).rowcount == 1


def supported() -> bool:
    """Only on the student's own computer. A website cannot reach their screen this way."""
    return not accounts.is_website() and (platform.system() == "Darwin" or shutil.which("notify-send") is not None)


def send(title: str, body: str) -> bool:
    """Shows a system notification. The text is passed as arguments, never as code."""
    if platform.system() == "Darwin":
        command = ["osascript", "-e", "on run argv", "-e", 'display notification (item 2 of argv) with title "RAMS" subtitle (item 1 of argv)',
                   "-e", "end run", title, body]
    elif shutil.which("notify-send"):
        command = ["notify-send", "--app-name=RAMS", "--", title, body]
    else:
        return False
    try:
        return subprocess.run(command, capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("Could not show a notification: %s", exc)
        return False


def check(now: Optional[datetime] = None, db_path=None) -> int:
    """Sends whatever is due and not sent yet. Returns how many."""
    settings = get_settings(db_path)
    if not settings["reminders"] or not supported():
        return 0
    return sum(send(r["title"], r["body"]) for r in due_reminders(now, settings["reminder_minutes"], db_path) if _claim(r["key"], db_path))


def _loop() -> None:
    while True:
        try:
            check()
        except Exception:
            logger.exception("Reminder check failed")
        time.sleep(30)


def start() -> None:
    """Starts the background check once per running app."""
    if not accounts.is_website() and os.getenv("RAMS_REMINDERS", "on").strip().lower() != "off" and _started.acquire(blocking=False):
        threading.Thread(target=_loop, name="rams-reminders", daemon=True).start()
