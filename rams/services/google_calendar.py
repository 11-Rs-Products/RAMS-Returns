"""Writes the student's accepted plan into a calendar of its own in their Google account, and keeps it up to date.

One way: RAMS changes Google, never the reverse. The permission it asks for covers only calendars RAMS made itself, so it cannot
see or change the student's other calendars. Reading those is a separate feature; see calendar_sync.py.

It needs a Google client, which whoever runs RAMS creates once (docs/GOOGLE_CALENDAR.md).
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from http.client import HTTPException
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from rams import accounts
from rams.db import get_db
from rams.services.calendar_sync import OWN_CALENDAR
from rams.services.planning import get_plan
from rams.services.settings import get_settings
from rams.timeutil import get_configured_timezone, now_local

logger = logging.getLogger(__name__)
VARIABLE = "GOOGLE_CALENDAR_ACCESS"
SCOPE = "https://www.googleapis.com/auth/calendar.app.created"
CONSENT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/calendar/v3"
NAME = OWN_CALENDAR
TIME_TO_ANSWER = 900      # seconds between leaving for Google and coming back
CHECK_AGAIN = 6 * 3600    # even when the plan did not change, in case something was changed in Google
AFTER_FAILURE = 600
_busy: Dict[str, threading.Lock] = defaultdict(threading.Lock)
_waiting: Dict[str, Dict[str, Any]] = {}  # per student: the question put to Google
_access: Dict[str, Dict[str, Any]] = {}   # per student: a pass that lasts an hour


class AccessEnded(ValueError):
    """Google no longer accepts the saved permission."""


class _Missing(Exception):
    """The calendar or event is not there."""


# ── The Google client ───────────────────────────────────────────────────

def client() -> Optional[Dict[str, str]]:
    """Belongs to RAMS, not to a student, so it comes from the environment in both versions."""
    found = {"client_id": os.getenv("GOOGLE_CLIENT_ID", "").strip(), "client_secret": os.getenv("GOOGLE_CLIENT_SECRET", "").strip()}
    return found if all(found.values()) else None


def save_client(client_id: str, client_secret: str) -> None:
    """Only on someone's own computer. The website's client is set by whoever runs it."""
    if accounts.is_website():
        raise ValueError("The website's Google client is set on the server.")
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if not client_id.endswith(".apps.googleusercontent.com") or len(client_id.split()) != 1:
        raise ValueError("The client ID ends in .apps.googleusercontent.com.")
    if len(client_secret.split()) != 1:
        raise ValueError("Paste the client secret too, without spaces.")
    accounts.save_secret("GOOGLE_CLIENT_ID", client_id)
    accounts.save_secret("GOOGLE_CLIENT_SECRET", client_secret)


# ── Permission ──────────────────────────────────────────────────────────

def connected() -> bool:
    return bool(accounts.get_secret(VARIABLE))


def return_address(page_url: str) -> str:
    """Where Google sends the student back to: the front page of this RAMS."""
    if accounts.is_website():
        return os.environ["RAMS_URL"].rstrip("/") + "/"
    parts = urlsplit(page_url)
    return f"{parts.scheme}://{parts.netloc}/"


def begin(page_url: str) -> str:
    """The Google page where the student says yes. Remembers the question, so only its own answer is accepted."""
    asked = client()
    if not asked:
        raise ValueError("RAMS has no Google client yet.")
    back, question = return_address(page_url), _waiting.get(accounts.current())
    if not question or question["back"] != back or time.time() - question["at"] > TIME_TO_ANSWER / 2:  # a page draws its link many times
        question = {"state": secrets.token_urlsafe(32), "verifier": secrets.token_urlsafe(64), "back": back, "at": time.time()}
        _waiting[accounts.current()] = question
    challenge = base64.urlsafe_b64encode(hashlib.sha256(question["verifier"].encode()).digest()).decode().rstrip("=")
    return CONSENT + "?" + urlencode({"client_id": asked["client_id"], "redirect_uri": question["back"], "response_type": "code", "scope": SCOPE, "state": question["state"],
                                      "code_challenge": challenge, "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent"})


def finish(answer: Dict[str, str], db_path=None) -> Dict[str, int]:
    """Uses what Google sent back. The state proves this student asked in this RAMS a moment ago."""
    student = accounts.current()
    question = _waiting.get(student)
    if not question or not secrets.compare_digest(question["state"].encode(), answer.get("state", "").encode()) or time.time() - question["at"] > TIME_TO_ANSWER:
        raise ValueError("That Google answer is too old or not meant for you. Connect again.")
    del _waiting[student]
    if not answer.get("code"):
        raise ValueError("Google Calendar was not connected, because permission was not given.")
    found = _token({"grant_type": "authorization_code", "code": answer["code"], "code_verifier": question["verifier"], "redirect_uri": question["back"]})
    if SCOPE not in found.get("scope", "").split() or not found.get("refresh_token"):
        raise ValueError("Google did not give RAMS permission to make its calendar. Connect again and leave the box ticked.")
    accounts.save_secret(VARIABLE, found["refresh_token"])
    _access[student] = {"token": found["access_token"], "until": time.time() + found.get("expires_in", 3600) - 120}
    return sync(db_path)


def disconnect(db_path=None) -> None:
    """Gives the permission back. The calendar and its events stay in Google, where the student can delete them."""
    student = accounts.current()
    with _busy[student]:
        token = accounts.get_secret(VARIABLE)
        accounts.save_secret(VARIABLE, "")
        _access.pop(student, None)
        _waiting.pop(student, None)
        with get_db(db_path) as conn:  # the calendar's id stays, so connecting again continues with the same one
            conn.execute("UPDATE google_calendar SET content = '', tried_at = 0, synced_at = NULL, error = NULL;")
    if token:
        try:
            _request("POST", REVOKE, form={"token": token})
        except (ValueError, _Missing) as exc:
            logger.warning("Google was not told about the disconnection: %s", exc)


# ── Talking to Google ───────────────────────────────────────────────────

def _request(method: str, url: str, body: Optional[Dict[str, Any]] = None, form: Optional[Dict[str, str]] = None, token: str = "") -> Dict[str, Any]:
    """Errors carry Google's short reason only, never an address, a code or a token."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = None
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    elif form is not None:
        data = urlencode(form).encode()
    try:
        with urlopen(Request(url, data=data, method=method, headers=headers), timeout=20) as response:
            return json.loads(response.read() or b"{}")
    except HTTPError as exc:
        try:
            reason = json.loads(exc.read()).get("error")
        except (ValueError, AttributeError, OSError):
            reason = None
        if reason == "invalid_grant":
            raise AccessEnded("Google ended RAMS's permission. Connect again.") from None
        if reason in ("invalid_client", "unauthorized_client", "redirect_uri_mismatch"):
            raise ValueError(f"Google does not accept RAMS's client ({reason}). See docs/GOOGLE_CALENDAR.md.") from None
        if exc.code == 401:
            raise AccessEnded("Google ended RAMS's permission. Connect again.") from None
        if exc.code in (404, 410):
            raise _Missing() from None
        if exc.code == 403 and isinstance(reason, dict) and "has not been used" in str(reason.get("message")):
            raise ValueError("The Google Calendar API is switched off for RAMS's client. See docs/GOOGLE_CALENDAR.md.") from None
        raise ValueError(f"Google Calendar answered with an error ({exc.code}). RAMS will try again.") from None
    except (OSError, HTTPException, ValueError):
        raise ValueError("Google Calendar could not be reached. RAMS will try again.") from None


def _token(form: Dict[str, str]) -> Dict[str, Any]:
    asked = client()
    if not asked:
        raise ValueError("RAMS has no Google client any more.")
    return _request("POST", TOKEN, form={**asked, **form})


def _api(method: str, path: str, body: Optional[Dict[str, Any]] = None, **query: Any) -> Dict[str, Any]:
    student = accounts.current()
    access = _access.get(student)
    if not access or access["until"] < time.time():
        found = _token({"grant_type": "refresh_token", "refresh_token": accounts.get_secret(VARIABLE)})
        access = _access[student] = {"token": found["access_token"], "until": time.time() + found.get("expires_in", 3600) - 120}
    return _request(method, API + path + ("?" + urlencode(query) if query else ""), body, token=access["token"])


# ── Keeping Google up to date ───────────────────────────────────────────

def _sessions(first_day: str, db_path=None) -> List[Dict[str, Any]]:
    with get_db(db_path) as conn:
        plans = [r["id"] for r in conn.execute("SELECT id FROM study_plans WHERE status = 'active' AND week_end >= ? ORDER BY id;", (first_day,))]
    return [s for p in plans for s in get_plan(p, db_path=db_path)["sessions"] if s["status"] == "scheduled" and s["date"] >= first_day]


def _utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _events(sessions: List[Dict[str, Any]], db_path=None) -> Dict[str, Dict[str, Any]]:
    """What the calendar should hold, by the time a session starts."""
    zone, settings = get_configured_timezone(), get_settings(db_path)
    # A phone channel already reminds the student, so Google would only repeat it.
    remind = settings["reminders"] and not accounts.get_secret("PHONE_CHANNEL")
    found = {}
    for s in sessions:
        start, end = (datetime.fromisoformat(f"{s['date']}T{s[k]}").replace(tzinfo=zone) for k in ("start_time", "end_time"))
        found[_utc(start)] = {
            "summary": f"Study: {s.get('task_title') or 'Session'}", "description": s.get("notes") or "",
            "start": {"dateTime": _utc(start)}, "end": {"dateTime": _utc(end)},
            "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": settings["reminder_minutes"]}] if remind else []},
        }
    return found


def _fingerprint(event: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()[:16]


def _same_moment(event: Dict[str, Any], wanted: Dict[str, Any]) -> bool:
    """False when the student dragged the event somewhere else in Google."""
    try:
        return all(_utc(datetime.fromisoformat(event[k]["dateTime"].replace("Z", "+00:00"))) == wanted[k]["dateTime"] for k in ("start", "end"))
    except (KeyError, ValueError):
        return False


def sync(db_path=None) -> Dict[str, int]:
    """Makes the RAMS calendar match the plan from now on. What is already past stays as a record. Raises ValueError when Google refuses."""
    with _busy[accounts.current()]:
        sessions = _sessions(now_local().date().isoformat(), db_path)
        events = _events(sessions, db_path)
        content = _fingerprint(events)
        with get_db(db_path) as conn:
            conn.execute("INSERT OR IGNORE INTO google_calendar (id) VALUES (1);")
            conn.execute("UPDATE google_calendar SET tried_at = ?;", (int(time.time()),))
            calendar_id = conn.execute("SELECT calendar_id FROM google_calendar;").fetchone()[0]
        try:
            try:
                result = _write(calendar_id, events) if calendar_id else None
            except _Missing:
                result = None  # deleted in Google, or made in another Google account
            if result is None:
                calendar = {"summary": NAME, "description": "Study sessions planned by RAMS. Change them in RAMS: changes made here are replaced."}
                if isinstance(get_configured_timezone(), ZoneInfo):  # otherwise it has no name Google knows
                    calendar["timeZone"] = str(get_configured_timezone())
                calendar_id = _api("POST", "/calendars", calendar)["id"]
                with get_db(db_path) as conn:
                    conn.execute("UPDATE google_calendar SET calendar_id = ?;", (calendar_id,))
                result = _write(calendar_id, events)
        except (ValueError, _Missing) as exc:
            problem = str(exc) or "Google Calendar did not keep the calendar RAMS made. RAMS will try again."
            if isinstance(exc, AccessEnded):
                accounts.save_secret(VARIABLE, "")
                _access.pop(accounts.current(), None)
            with get_db(db_path) as conn:
                conn.execute("UPDATE google_calendar SET error = ?;", (problem,))
            raise ValueError(problem) from None
        with get_db(db_path) as conn:
            conn.execute("UPDATE google_calendar SET content = ?, synced_at = ?, error = NULL;", (content, int(time.time())))
        return result


def _write(calendar_id: str, events: Dict[str, Dict[str, Any]]) -> Dict[str, int]:
    base, now = f"/calendars/{quote(calendar_id, safe='')}/events", _utc(now_local())
    have: Dict[str, Dict[str, Any]] = {}
    done = {"added": 0, "changed": 0, "removed": 0}
    page: Dict[str, str] = {}
    listed: List[Dict[str, Any]] = []
    while True:
        answer = _api("GET", base, timeMin=now, singleEvents="true", maxResults=2500, **page)
        listed += answer.get("items", [])
        if not answer.get("nextPageToken"):
            break
        page = {"pageToken": answer["nextPageToken"]}
    for event in listed:
        slot = event.get("extendedProperties", {}).get("private", {}).get("rams_slot")
        if not slot or slot <= now:
            continue  # added by the student, or already begun
        if slot in events and slot not in have:
            have[slot] = event
        else:
            _remove(base, event["id"])
            done["removed"] += 1
    for slot, event in events.items():
        if slot <= now:
            continue
        mark = _fingerprint(event)
        body = {**event, "extendedProperties": {"private": {"rams_slot": slot, "rams_mark": mark}}}
        old = have.get(slot)
        if not old:
            _api("POST", base, body)
            done["added"] += 1
        elif old["extendedProperties"]["private"].get("rams_mark") != mark or not _same_moment(old, event):
            _api("PATCH", f"{base}/{quote(old['id'], safe='')}", body)
            done["changed"] += 1
    return done


def _remove(base: str, event_id: str) -> None:
    try:
        _api("DELETE", f"{base}/{quote(event_id, safe='')}")
    except _Missing:
        pass  # gone already


def sync_if_needed(db_path=None) -> bool:
    """For the background: writes when the plan changed, and now and then to repair what was changed in Google."""
    if not connected() or not client():
        return False
    state, clock = status(db_path), time.time()
    waited = clock - state["tried_at"]
    if state["error"]:
        due = waited > AFTER_FAILURE
    else:
        due = waited > CHECK_AGAIN or state["content"] != _fingerprint(_events(_sessions(now_local().date().isoformat(), db_path), db_path))
    if due:
        try:
            sync(db_path)
        except ValueError as exc:  # already saved for the settings page
            logger.warning("Google Calendar: %s", exc)
    return due


def status(db_path=None) -> Dict[str, Any]:
    with get_db(db_path) as conn:
        row = conn.execute("SELECT * FROM google_calendar;").fetchone()
    return dict(row) if row else {"calendar_id": None, "content": "", "tried_at": 0, "synced_at": None, "error": None}
