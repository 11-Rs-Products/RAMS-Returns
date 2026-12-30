"""Reminders on a phone, through the free ntfy app. They arrive even while RAMS is closed.

RAMS hands the next three days of reminders to the ntfy service, which holds each one until its time. When a plan changes, RAMS
moves or cancels what it handed over. Anyone who knows the channel's name can read it, so the name is long, random and kept with
the AI keys, never in the database, an export or a log.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from http.client import HTTPException
from typing import Any, Dict, Optional
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from rams import accounts
from rams.db import get_db
from rams.services.planning import get_plan_covering
from rams.services.reminders import MORNING, summary
from rams.services.settings import get_settings
from rams.timeutil import get_configured_timezone, now_local

logger = logging.getLogger(__name__)
VARIABLE = "PHONE_CHANNEL"
AHEAD = timedelta(days=3) - timedelta(minutes=10)  # the service holds a message for three days at most
WAIT_AFTER_FAILURE = 300  # seconds
_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # none that look alike, because some students type it
_busy: Dict[str, threading.Lock] = defaultdict(threading.Lock)
_quiet_until: Dict[str, float] = {}


def server() -> str:
    return (os.getenv("NTFY_SERVER", "").strip() or "https://ntfy.sh").rstrip("/")


def channel() -> str:
    return accounts.get_secret(VARIABLE)


def connect() -> str:
    """Chooses a new private channel for this student and returns its name."""
    if not channel():
        accounts.save_secret(VARIABLE, "rams-" + "-".join("".join(secrets.choice(_LETTERS) for _ in range(4)) for _ in range(4)))
    return channel()


def disconnect(db_path=None) -> None:
    """Cancels what is waiting and forgets the channel. Nothing more can be sent to it."""
    with _busy[accounts.current()]:
        name = channel()
        with get_db(db_path) as conn:
            waiting = [r["key"] for r in conn.execute("SELECT key FROM phone_reminders WHERE send_at > ?;", (int(time.time()),))]
            conn.execute("DELETE FROM phone_reminders;")
        accounts.save_secret(VARIABLE, "")
    try:
        for key in waiting if name else []:
            _call("DELETE", f"/{name}/{key}")
    except ValueError as exc:
        logger.warning("Some phone reminders could not be cancelled: %s", exc)


def _call(method: str, path: str = "/", body: Optional[Dict[str, Any]] = None) -> None:
    """Errors never include the address, because it contains the channel."""
    request = Request(server() + path, method=method, data=json.dumps(body).encode() if body else None, headers={"User-Agent": "Reminders/1.0"})
    try:
        with urlopen(request, timeout=15) as response:
            response.read()
    except HTTPError as exc:
        raise ValueError("The phone service has reached its limit for now. Try again later." if exc.code == 429
                         else f"The phone service answered with an error ({exc.code}).") from None
    except (OSError, HTTPException):
        raise ValueError("The phone service could not be reached. Check your internet connection.") from None


def send_test() -> None:
    _call("POST", body={"topic": connect(), "title": "It works", "message": "Your study reminders will look like this.", "tags": ["white_check_mark"]})


def wanted(now: Optional[datetime] = None, db_path=None) -> Dict[str, Dict[str, Any]]:
    """Every reminder for the next three days: {key: when, title, body}. Pure reading; sends nothing."""
    now = now or now_local()
    zone = now.tzinfo or get_configured_timezone()
    settings = get_settings(db_path)
    named, lead = settings["phone_names"], settings["reminder_minutes"]
    found: Dict[str, Dict[str, Any]] = {}
    for offset in range(4):
        day = now.date() + timedelta(days=offset)
        plan = get_plan_covering(day.isoformat(), db_path=db_path)
        for s in plan["sessions"] if plan and plan["status"] == "active" else []:
            if s["date"] != day.isoformat() or s["status"] != "scheduled":
                continue
            start = datetime.fromisoformat(f"{s['date']}T{s['start_time']}").replace(tzinfo=zone)
            if start > now:
                # Named after its time, not its id, so replanning does not resend what stayed the same.
                found[f"s-{s['date']}-{s['start_time'].replace(':', '')}"] = {
                    "when": start - timedelta(minutes=lead), "title": (s.get("task_title") if named else None) or "Study session",
                    "body": f"{s['start_time']} to {s['end_time']}."}
        morning = datetime(day.year, day.month, day.day, MORNING, tzinfo=zone)
        lines = summary(day, db_path) if morning > now else []
        if lines:
            found[f"d-{day}"] = {"when": morning, "title": "Coming up", "body": " ".join(lines) if named else "Something is due soon. Open RAMS to see what."}
    return {key: r for key, r in found.items() if r["when"] <= now + AHEAD}


def sync(now: Optional[datetime] = None, db_path=None) -> int:
    """Makes the waiting reminders match the plan. Returns how many were sent, moved or cancelled."""
    student = accounts.current()
    if not channel() or _quiet_until.get(student, 0) > time.time():
        return 0
    with _busy[student]:
        name = channel()
        if not name:
            return 0
        now = now or now_local()
        clock = int(now.timestamp())
        want = wanted(now, db_path)
        with get_db(db_path) as conn:
            conn.execute("DELETE FROM phone_reminders WHERE send_at < ?;", (clock - 2 * 86400,))
            have = {r["key"]: dict(r) for r in conn.execute("SELECT * FROM phone_reminders;")}
        changes = 0
        try:
            for key in [k for k, r in have.items() if k not in want and r["send_at"] > clock]:
                _call("DELETE", f"/{name}/{key}")
                with get_db(db_path) as conn:
                    conn.execute("DELETE FROM phone_reminders WHERE key = ?;", (key,))
                changes += 1
            for key, r in want.items():
                at = int(r["when"].timestamp())
                content = hashlib.sha256(f"{r['title']}\n{r['body']}".encode()).hexdigest()[:16]
                old = have.get(key)
                if old and (old["send_at"] <= clock or (old["send_at"], old["content"]) == (at, content)):
                    continue  # already delivered, or nothing changed
                body = {"topic": name, "title": r["title"], "message": r["body"], "sequence_id": key, "tags": ["books" if key[0] == "s" else "calendar"]}
                if at > clock + 15:
                    body["delay"] = str(at)
                _call("POST", body=body)
                with get_db(db_path) as conn:
                    conn.execute("INSERT OR REPLACE INTO phone_reminders (key, send_at, content) VALUES (?, ?, ?);", (key, at, content))
                changes += 1
        except ValueError as exc:
            _quiet_until[student] = time.time() + WAIT_AFTER_FAILURE
            logger.warning("Phone reminders: %s", exc)
        return changes
