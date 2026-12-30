"""Reads the student's online calendar through its private iCal link, so plans avoid what is on it. One way: nothing is written back.

The link works like a password. It is kept with the AI keys (see accounts.py), and never in the database, an export, a log or an error message.
"""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import re
import socket
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from dateutil.rrule import rrulestr

from rams import accounts
from rams.db import get_db, init_db
from rams.services.availability import list_one_time_commitments
from rams.services.importer import event_fields, event_name, length, local, moment, stamp
from rams.timeutil import today_local

logger = logging.getLogger(__name__)
VARIABLE = "CALENDAR_ICS_URL"
DAYS_AHEAD = 60
EVERY_MINUTES = 15
MAX_BYTES = 20_000_000
TREATMENTS = ("busy", "study", "ignore")
OWN_CALENDAR = "RAMS study plan"  # see google_calendar.py
_started = threading.Lock()
_syncing: Dict[str, threading.Lock] = defaultdict(threading.Lock)  # one per student

Event = Tuple[str, str, str, str]  # name, date, start, end


# ── The link ────────────────────────────────────────────────────────────

def links() -> List[str]:
    return accounts.get_secret(VARIABLE).split()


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


def _id(link: str) -> str:
    """A fingerprint, so the database can tell calendars apart without holding the link."""
    return hashlib.sha256(link.encode()).hexdigest()[:16]


def _remember(wanted: List[str]) -> None:
    accounts.save_secret(VARIABLE, " ".join(wanted))


def connect(link: str, db_path=None) -> Dict[str, Any]:
    """Tries the link first, and remembers it only if it works."""
    link = check_link(link)
    _read(link)
    with _syncing[accounts.current()]:
        _remember(list(dict.fromkeys(links() + [link])))
    return sync(db_path)


def remove(calendar_id: str, db_path=None) -> Dict[str, Any]:
    """Forgets one calendar and its events. The others stay."""
    with _syncing[accounts.current()]:
        _remember([link for link in links() if _id(link) != calendar_id])
        with get_db(db_path) as conn:
            conn.execute("DELETE FROM one_time_commitments WHERE source = 'calendar' AND origin = ?;", (calendar_id,))
    return sync(db_path)  # an event that is also in another calendar comes back


def disconnect(db_path=None) -> None:
    """Forgets every link, the events that came from them, and what was chosen for those events."""
    with _syncing[accounts.current()]:
        _remember([])
        with get_db(db_path) as conn:
            conn.execute("DELETE FROM one_time_commitments WHERE source = 'calendar';")
            conn.execute("DELETE FROM calendars;")
            conn.execute("DELETE FROM calendar_choices;")


def _check_host(link: str) -> None:
    """On the website, a link may only lead to the public internet, never into the server's own network."""
    if not accounts.is_website():
        return
    parts = urlsplit(link)
    try:
        found = {info[4][0] for info in socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        raise ValueError("The calendar could not be reached. Check the link.") from None
    if parts.port not in (None, 443) or not found or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found):
        raise ValueError("That link does not lead to a public calendar site.")


class _HttpsOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise ValueError("The calendar link leads to an unprotected page, so RAMS did not open it.")
        _check_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(link: str) -> bytes:
    _check_host(link)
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
    if f"X-WR-CALNAME:{OWN_CALENDAR}" in text[:2000]:
        raise ValueError("That is the calendar RAMS writes your plan into. Connect one of your own.")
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

def _name(text: str) -> str:
    found = re.search(r"^X-WR-CALNAME:(.+)$", text[:5000], re.M)
    return found.group(1).strip().replace("\\,", ",").replace("\\;", ";")[:100] if found else "Calendar"


def sync(db_path=None) -> Dict[str, Any]:
    """Makes RAMS match the calendars. One that cannot be read keeps the events it had, and does not hold up the others."""
    with _syncing[accounts.current()]:
        first = today_local()
        read: Dict[str, Tuple[str, Set[Event], int]] = {}
        failed: Dict[str, str] = {}
        for link in links():
            try:
                text = _read(link)
                read[_id(link)] = (_name(text), *read_events(text, first, first + timedelta(days=DAYS_AHEAD)))
            except ValueError as exc:
                failed[_id(link)] = str(exc)
        with get_db(db_path) as conn:
            rows = conn.execute("SELECT id, activity_name, date, start_time, end_time, source, origin FROM one_time_commitments;").fetchall()
            typed = {(r["activity_name"].lower(), r["date"], r["start_time"]) for r in rows if r["source"] != "calendar"}
            have = {tuple(r)[1:5]: r for r in rows if r["source"] == "calendar"}
            wanted: Dict[Event, Optional[str]] = {}
            for calendar_id, (_, events, _) in read.items():
                for e in events:
                    if (e[0].lower(), e[1], e[2]) not in typed:
                        wanted.setdefault(e, calendar_id)
            for e, r in have.items():
                if failed and (r["origin"] is None or r["origin"] in failed):
                    wanted.setdefault(e, r["origin"])
            new = sorted(set(wanted) - set(have))
            gone = [(r["id"],) for e, r in have.items() if e not in wanted]
            conn.executemany("DELETE FROM one_time_commitments WHERE id = ?;", gone)
            conn.executemany("UPDATE one_time_commitments SET origin = ? WHERE id = ?;",
                             [(wanted[e], r["id"]) for e, r in have.items() if e in wanted and wanted[e] != r["origin"]])
            conn.executemany("INSERT INTO one_time_commitments (activity_name, date, start_time, end_time, source, origin) VALUES (?, ?, ?, ?, 'calendar', ?);",
                             [(*e, wanted[e]) for e in new])
            known = [*read, *failed]
            conn.execute(f"DELETE FROM calendars WHERE id NOT IN ({', '.join('?' * len(known))});", known)
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.executemany("INSERT OR REPLACE INTO calendars (id, name, synced_at, events, whole_days, error) VALUES (?, ?, ?, ?, ?, NULL);",
                             [(i, name, now, len(events), whole_days) for i, (name, events, whole_days) in read.items()])
            conn.executemany("INSERT INTO calendars (id, error) VALUES (?, ?) ON CONFLICT (id) DO UPDATE SET error = excluded.error;", list(failed.items()))
        return {"events": len(wanted), "added": len(new), "removed": len(gone), "errors": list(failed.values())}


def status(db_path=None) -> List[Dict[str, Any]]:
    """The connected calendars, in the order they were added."""
    with get_db(db_path) as conn:
        rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM calendars;")}
    blank = {"name": "Calendar", "synced_at": None, "events": 0, "whole_days": 0, "error": None}
    return [rows.get(_id(link), {**blank, "id": _id(link)}) for link in links()]


# ── What events mean to the student ─────────────────────────────────────

def upcoming(db_path=None) -> List[Dict[str, Any]]:
    """Calendar events by name: how often each comes up, when it is next, and how RAMS treats it."""
    grouped: Dict[str, Dict[str, Any]] = {}
    for c in list_one_time_commitments(date_from=today_local().isoformat(), db_path=db_path, treat_as=TREATMENTS):
        if c["source"] == "calendar":
            entry = grouped.setdefault(c["activity_name"].lower(), {**{k: c[k] for k in ("date", "start_time", "end_time", "treat_as")}, "name": c["activity_name"], "times": 0})
            entry["times"] += 1
    return list(grouped.values())


def choose(name: str, treat_as: str, db_path=None) -> Dict[str, Any]:
    """Sets how RAMS treats every calendar event with this name: 'busy', 'study' or 'ignore'."""
    if treat_as not in TREATMENTS:
        raise ValueError(f"Choose one of {', '.join(TREATMENTS)}.")
    events = upcoming(db_path)
    wanted = name.strip().lower()
    matches = [e for e in events if e["name"].lower() == wanted] or [e for e in events if wanted and all(w in e["name"].lower() for w in wanted.split())]
    if not matches:
        raise ValueError(f"No calendar event is called '{name}'. Coming up: {', '.join(e['name'] for e in events[:15]) or 'nothing'}.")
    if len(matches) > 1:
        raise ValueError(f"Several calendar events match '{name}': {', '.join(e['name'] for e in matches[:15])}. Choose them one at a time.")
    found = matches[0]["name"]
    with get_db(db_path) as conn:
        if treat_as == "busy":
            conn.execute("DELETE FROM calendar_choices WHERE name = ?;", (found,))
        else:
            conn.execute("INSERT OR REPLACE INTO calendar_choices (name, treat_as) VALUES (?, ?);", (found, treat_as))
    return {**matches[0], "treat_as": treat_as}


def _sync_everyone() -> None:
    for student in accounts.everyone():
        with accounts.acting_as(student):
            try:
                if links():
                    init_db()  # the student may not have been here since the last update
                    for problem in sync()["errors"]:
                        logger.warning("Calendar sync: %s", problem)
            except Exception as exc:  # the type only: a message could contain the link
                logger.error("Calendar sync failed (%s)", type(exc).__name__)


def _loop() -> None:
    while True:
        _sync_everyone()
        time.sleep(EVERY_MINUTES * 60)


def start() -> None:
    """Starts the background sync once per running app."""
    if os.getenv("RAMS_CALENDAR_SYNC", "on").strip().lower() != "off" and _started.acquire(blocking=False):
        threading.Thread(target=_loop, name="rams-calendar", daemon=True).start()
