"""Reads the student's online calendar through its private iCal link, so plans avoid what is on it. One way: nothing is written back.

The link works like a password. It lives in .env, and never in the database, an export, a log or an error message.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from dateutil.rrule import rrulestr
from dotenv import set_key, unset_key

from rams.db import get_db
from rams.services.importer import event_fields, event_name, length, local, moment, stamp
from rams.timeutil import today_local

logger = logging.getLogger(__name__)
VARIABLE = "CALENDAR_ICS_URL"
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DAYS_AHEAD = 60
EVERY_MINUTES = 15
MAX_BYTES = 20_000_000
_started = threading.Lock()
_syncing = threading.Lock()

Event = Tuple[str, str, str, str]  # name, date, start, end


# ── The link ────────────────────────────────────────────────────────────

def links() -> List[str]:
    return os.getenv(VARIABLE, "").split()


def check_link(link: str) -> str:
    link = link.strip()
    if link.lower().startswith("webcal://"):
        link = "https://" + link[9:]
    parts = urlsplit(link)
    if parts.scheme != "https" or not parts.netloc or len(link.split()) != 1:
        raise ValueError("Paste the whole link. It starts with https:// or webcal://.")
    if parts.netloc.endswith("google.com") and not parts.path.endswith(".ics"):
        raise ValueError("That is a Google Calendar page, not the private link. Copy “Secret address in iCal format”, which ends in basic.ics.")
    return link


def connect(link: str, db_path=None) -> Dict[str, Any]:
    """Tries the link first, and remembers it only if it works."""
    link = check_link(link)
    _read(link)
    wanted = " ".join(dict.fromkeys(links() + [link]))
    ENV_FILE.touch(mode=0o600, exist_ok=True)
    set_key(str(ENV_FILE), VARIABLE, wanted)
    os.environ[VARIABLE] = wanted
    return sync(db_path)


def disconnect(db_path=None) -> None:
    """Forgets the links and removes the events that came from them."""
    with _syncing:
        if ENV_FILE.exists() and VARIABLE in ENV_FILE.read_text(encoding="utf-8"):
            unset_key(str(ENV_FILE), VARIABLE)
        os.environ.pop(VARIABLE, None)
        with get_db(db_path) as conn:
            conn.execute("DELETE FROM one_time_commitments WHERE source = 'calendar';")
            conn.execute("DELETE FROM calendar_sync;")


class _HttpsOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise ValueError("The calendar link leads to an unprotected page, so RAMS did not open it.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(link: str) -> bytes:
    with build_opener(_HttpsOnly).open(Request(link, headers={"User-Agent": "RAMS-Calendar/1.0"}), timeout=20) as response:
        return response.read(MAX_BYTES + 1)


def _refused(link: str) -> str:
    """Why a site turned the link away, as far as its shape tells. Never repeats the link."""
    if urlsplit(link).netloc.endswith("google.com"):
        if "/public/" in link:
            return ("That is the public address, which only works if your calendar is open to everyone. "
                    "Copy “Secret address in iCal format” instead. It is the last box under Integrate calendar.")
        if "/private-" not in link:
            return "Part of the link is missing. Use the copy button next to “Secret address in iCal format”, then paste it here."
        return ("Google doesn't recognise this secret address. Copy it again with the copy button. If it still fails, "
                "click Reset next to it in Google Calendar and copy the new one.")
    return "The calendar site doesn't accept this link. It may have been reset, so copy it again."


def _read(link: str) -> str:
    try:
        data = _fetch(link)
    except HTTPError as exc:
        if exc.code in (401, 403, 404, 410):
            raise ValueError(_refused(link)) from None
        raise ValueError(f"The calendar site answered with an error ({exc.code}). Try again later.") from None
    except (OSError, HTTPException):
        raise ValueError("The calendar could not be reached. Check your internet connection.") from None
    if len(data) > MAX_BYTES:
        raise ValueError("This calendar is too large to read.")
    text = data.decode("utf-8", errors="replace")
    if "BEGIN:VCALENDAR" not in text:
        raise ValueError("That link does not lead to a calendar.")
    return text


# ── Reading events ──────────────────────────────────────────────────────

def _starts(fields: Dict[str, List[Tuple[str, str]]], start: datetime, until: datetime) -> List[datetime]:
    """Every start of a repeating event up to `until`, worked out in the event's own time zone."""
    if "RRULE" not in fields:
        return [start]
    parts = dict(p.split("=", 1) for p in fields["RRULE"][0][1].upper().split(";") if "=" in p)
    if parts.get("FREQ") not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY") or parts.get("INTERVAL", "1").strip("0") == "":
        return [start]
    if parts.get("UNTIL"):
        last, whole_day = stamp("", parts["UNTIL"])
        if last.tzinfo and start.tzinfo:
            last = last.astimezone(start.tzinfo)
        elif last.tzinfo:
            last = local(last)
        parts["UNTIL"] = f"{last.replace(hour=23, minute=59) if whole_day else last:%Y%m%dT%H%M%S}"
    rule = rrulestr(";".join(f"{k}={v}" for k, v in parts.items()), dtstart=start.replace(tzinfo=None))
    end = until.replace(tzinfo=None) + timedelta(days=1)
    return [s.replace(tzinfo=start.tzinfo) for s in rule.between(start.replace(tzinfo=None) - timedelta(seconds=1), end)]


def _declined(fields: Dict[str, List[Tuple[str, str]]], owner: str) -> bool:
    return bool(owner) and any("PARTSTAT=DECLINED" in params.upper() and owner in value.lower() for params, value in fields.get("ATTENDEE", []))


def read_events(text: str, first: date, last: date) -> Tuple[Set[Event], int]:
    """(busy times between two days, number of whole-day entries left out)."""
    owner = ""  # Google names a main calendar after its owner's address
    for line in text[:2000].splitlines():
        if line.startswith("X-WR-CALNAME:") and "@" in line:
            owner = line.split(":", 1)[1].strip().lower()
    entries = event_fields(text)
    moved = set()  # single occurrences that were changed or cancelled
    for f in entries:
        if "RECURRENCE-ID" in f:
            try:
                moved.add((f.get("UID", [("", "")])[0][1], moment(*f["RECURRENCE-ID"][0])[0]))
            except ValueError:
                continue
    found: Set[Event] = set()
    whole_days = 0
    window_end = datetime.combine(last + timedelta(days=1), datetime.min.time())
    for f in entries:
        name, uid = event_name(f), f.get("UID", [("", "")])[0][1]
        value = lambda key: f.get(key, [("", "")])[0][1].upper()
        if "DTSTART" not in f or value("STATUS") == "CANCELLED" or value("TRANSP") == "TRANSPARENT" or _declined(f, owner):
            continue
        if uid.endswith("@rams.local"):  # study sessions exported from RAMS must not block their own replacement
            continue
        try:
            start, whole_day = stamp(*f["DTSTART"][0])
            if whole_day:
                whole_days += any(first <= s.date() <= last for s in _starts(f, start, window_end))
                continue
            span = local(stamp(*f["DTEND"][0])[0]) - local(start) if "DTEND" in f else length(value("DURATION"))
            skipped = {moment(params, v)[0] for params, values in f.get("EXDATE", []) for v in values.split(",")}
            starts = _starts(f, start, window_end)
        except (ValueError, OverflowError):
            continue
        for begin in (local(s) for s in starts):
            if begin in skipped or ("RECURRENCE-ID" not in f and (uid, begin) in moved):
                continue
            found.update(_pieces(name or "Busy", begin, begin + span, first, last))
    return found, whole_days


def _pieces(name: str, begin: datetime, end: datetime, first: date, last: date) -> List[Event]:
    """One piece a day, because RAMS stores a commitment on a single date."""
    pieces = []
    day = max(begin.date(), first)
    while day <= min(end.date(), last):
        start = f"{begin:%H:%M}" if day == begin.date() else "00:00"
        stop = f"{end:%H:%M}" if day == end.date() else "23:59"
        if start < stop:
            pieces.append((name[:200], day.isoformat(), start, stop))
        day += timedelta(days=1)
    return pieces


# ── Syncing ─────────────────────────────────────────────────────────────

def sync(db_path=None) -> Dict[str, Any]:
    """Makes RAMS match the calendar. If any link cannot be read, what was there before stays."""
    with _syncing:
        first = today_local()
        found: Set[Event] = set()
        whole_days = 0
        try:
            for link in links():
                events, left_out = read_events(_read(link), first, first + timedelta(days=DAYS_AHEAD))
                found |= events
                whole_days += left_out
        except ValueError as exc:
            with get_db(db_path) as conn:
                conn.execute("INSERT INTO calendar_sync (id, error) VALUES (1, ?) ON CONFLICT (id) DO UPDATE SET error = excluded.error;", (str(exc),))
            raise
        with get_db(db_path) as conn:
            rows = conn.execute("SELECT id, activity_name, date, start_time, end_time, source FROM one_time_commitments;").fetchall()
            typed = {(r["activity_name"].lower(), r["date"], r["start_time"]) for r in rows if r["source"] != "calendar"}
            wanted = {e for e in found if (e[0].lower(), e[1], e[2]) not in typed}
            have = {tuple(r)[1:5]: r["id"] for r in rows if r["source"] == "calendar"}
            conn.executemany("DELETE FROM one_time_commitments WHERE id = ?;", [(i,) for e, i in have.items() if e not in wanted])
            conn.executemany("INSERT INTO one_time_commitments (activity_name, date, start_time, end_time, source) VALUES (?, ?, ?, ?, 'calendar');",
                             sorted(wanted - set(have)))
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute("INSERT INTO calendar_sync (id, synced_at, events, whole_days, error) VALUES (1, ?, ?, ?, NULL) ON CONFLICT (id) DO UPDATE SET "
                         "synced_at = excluded.synced_at, events = excluded.events, whole_days = excluded.whole_days, error = NULL;", (now, len(wanted), whole_days))
        return {"events": len(wanted), "added": len(wanted - set(have)), "removed": len(set(have) - wanted), "whole_days": whole_days}


def status(db_path=None) -> Optional[Dict[str, Any]]:
    with get_db(db_path) as conn:
        row = conn.execute("SELECT * FROM calendar_sync WHERE id = 1;").fetchone()
    return dict(row) if row else None


def _loop() -> None:
    while True:
        if links():
            try:
                sync()
            except ValueError as exc:
                logger.warning("Calendar sync: %s", exc)
            except Exception as exc:  # the type only: a message could contain the link
                logger.error("Calendar sync failed (%s)", type(exc).__name__)
        time.sleep(EVERY_MINUTES * 60)


def start() -> None:
    """Starts the background sync once per running app."""
    if os.getenv("RAMS_CALENDAR_SYNC", "on").strip().lower() != "off" and _started.acquire(blocking=False):
        threading.Thread(target=_loop, name="rams-calendar", daemon=True).start()
