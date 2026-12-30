"""What is different about internships: pay, weekly hours, hidden fees, and whether one fits around classes."""
from __future__ import annotations

import html
import re
from datetime import timedelta
from typing import Any, Dict, Optional

from rams.services.availability import ORDERED_WEEKDAYS, list_recurring_schedules
from rams.services.habits import get_habits, study_windows
from rams.services.planning import (
    _free_windows,
    _hhmm_to_min,
    _open_tasks_and_remaining,
)
from rams.timeutil import due_day_and_cutoff, today_local

KIND = "internship"
MODES = {"wfh": "remote", "in_office": "office", "hybrid": "hybrid", "on_field": "field"}
MODE_NAMES = {"remote": "From home", "office": "In office", "hybrid": "Hybrid", "field": "On the field"}
TIMING_NAMES = {"full_time": "Full time", "part_time": "Part time", "contractual": "Contract"}
USUAL_HOURS = {"full_time": 40.0, "part_time": 20.0}  # used only when the listing states no hours
OFFICE_HOURS = (9 * 60, 18 * 60)


# ── Reading a listing ───────────────────────────────────────────────────

def _range(low: str, high: Optional[str]) -> float:
    return float(high or low)


def read_details(job: Dict[str, Any], text: str) -> Dict[str, Any]:
    """Pay, mode and hours from a listing's job details, and what only its text says."""
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text or "")).split())
    return {
        "work_mode": MODES.get(job.get("type")), "commitment": job.get("timing"), "stipend": _stipend(job),
        "duration": _duration(text), "weekly_hours": _weekly_hours(text), "fee_warning": find_fee(text),
    }


def _stipend(job: Dict[str, Any]) -> Optional[str]:
    if job.get("paid_unpaid") == "unpaid":
        return "Unpaid"
    if job.get("paid_unpaid") != "paid":
        return None
    low, high = job.get("min_salary"), job.get("max_salary")
    if not (low or high) or not job.get("show_salary", 1):
        return "Paid, amount not stated"
    sign = "₹" if job.get("currency") in ("fa-rupee", None) else ""
    amounts = [f"{sign}{int(v):,}" for v in dict.fromkeys(v for v in (low, high) if v)]
    period = {"monthly": " a month", "weekly": " a week", "yearly": " a year", "annually": " a year"}.get(job.get("pay_in"), "")
    return "–".join(amounts) + period


def _duration(text: str) -> Optional[str]:
    match = re.search(r"\bduration\b[^.\d]{0,30}(\d{1,2}(?:\s*(?:-|–|to)\s*\d{1,2})?)\s*(month|week)s?\b", text, re.I) \
        or re.search(r"\b(\d{1,2})[\s-]*(month|week)s?\s+(?:long\s+)?internship\b", text, re.I)
    if not match:
        return None
    amount = re.sub(r"\s*(?:-|–|to)\s*", "–", match.group(1))
    return f"{amount} {match.group(2).lower()}{'' if amount == '1' else 's'}"


def _weekly_hours(text: str) -> Optional[float]:
    """The upper end of what is stated. A day counts five times."""
    match = re.search(r"\b(\d{1,2})(?:\s*(?:-|–|to)\s*(\d{1,2}))?\s*(?:\+\s*)?(?:hours?|hrs?)\s*(?:/|per|a|each|every)\s*(day|week)\b", text, re.I)
    if not match:
        return None
    hours = _range(match.group(1), match.group(2)) * (5 if match.group(3).lower() == "day" else 1)
    return hours if 1 <= hours <= 70 else None


_FEE = re.compile(r"\b(?:registration|training|enrol+ment|program(?:me)?|course|application|certificat(?:e|ion)|onboarding|joining|processing)\s+(?:fees?|charges?)\b"
                  r"|\b(?:security|refundable)\s+deposit\b|\bfees?\s+of\s+(?:₹|rs\.?|inr)", re.I)
_NO_FEE = re.compile(r"\b(?:no|not|never|without|zero|free|nil|don't|doesn't|won't|waived)\b", re.I)


def find_fee(text: str) -> Optional[str]:
    """The sentence that asks the student to pay, or None. Sentences saying there is no fee are ignored."""
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z₹])", text):
        found = _FEE.search(sentence)
        if found and not _NO_FEE.search(sentence):
            start = max(0, found.start() - 90)
            return ("…" if start else "") + sentence[start:found.end() + 90].strip()
    return None


# ── Fitting one into the week ───────────────────────────────────────────

def typical_week(db_path=None) -> Optional[Dict[str, float]]:
    """Free hours in an ordinary week, and class or work hours during office hours. None without a routine."""
    recurring = list_recurring_schedules(db_path=db_path)
    if not recurring:
        return None
    habits = get_habits(db_path)
    free = busy = 0
    for number, name in enumerate(ORDERED_WEEKDAYS):
        today = [r for r in recurring if name in r["days_list"]]
        spans = [(_hhmm_to_min(r["start_time"]), _hhmm_to_min(r["end_time"])) for r in today]
        windows = [w for begin, end in study_windows(number, habits) for w in _free_windows(spans, begin, end, 30)]
        free += min(habits["study_hours"] * 60, sum(b - a for a, b in windows))
        if number < 5:
            open_time = _free_windows([s for r, s in zip(today, spans) if r["category"] in ("class", "work")], *OFFICE_HOURS, 0)
            busy += OFFICE_HOURS[1] - OFFICE_HOURS[0] - sum(b - a for a, b in open_time)
    # Work due in the next four weeks, spread evenly.
    tasks, remaining = _open_tasks_and_remaining(db_path)
    limit = today_local() + timedelta(days=28)
    own = sum(remaining[t["id"]] for t in tasks if (due_day_and_cutoff(t["due_at"])[0] or limit) <= limit) / 4
    return {"free": free / 60, "own_work": own / 60, "classes_in_office_hours": busy / 60}


def weekly_fit(opp: Dict[str, Any], weekly_hours: Optional[float] = None, week: Optional[Dict[str, float]] = None, db_path=None) -> Dict[str, Any]:
    """Would its weekly hours fit around classes and the student's own work?"""
    stated = weekly_hours or opp.get("weekly_hours")
    timing = opp.get("commitment")
    needs = float(stated or USUAL_HOURS.get(timing or "", USUAL_HOURS["part_time"]))
    week = week or typical_week(db_path)
    result = {"weekly_hours": needs, "assumed": not stated, "free_hours": None}
    if not week:
        return {**result, "verdict": "unknown", "message": "Add your classes and sleep under Routine to see whether the weekly hours fit."}
    left = max(0.0, week["free"] - week["own_work"])
    result["free_hours"] = round(left, 1)
    clash = week["classes_in_office_hours"] if timing == "full_time" and needs >= 30 else 0
    amount = f"about {needs:g}h a week"
    if timing == "full_time" and needs < 30:
        fewer = f"The listing says full time, so {needs:g}h a week is not what it offers. Ask the employer before relying on it."
        if needs <= left:
            return {**result, "verdict": "tight", "message": fewer}
    if needs > left:
        return {**result, "verdict": "does_not_fit", "message": f"It needs {amount}, and you have about {left:.0f}h free after classes and your own work."}
    if clash >= 1:
        return {**result, "verdict": "does_not_fit" if clash >= 5 else "tight",
                "message": f"It is full time, and office hours clash with about {clash:.0f}h of your classes a week. "
                           "It could still work if the hours are flexible or it starts after term."}
    if needs > left * 0.8:
        return {**result, "verdict": "tight", "message": f"It needs {amount} of the {left:.0f}h you have free. That leaves little slack."}
    return {**result, "verdict": "fits", "message": f"It needs {amount}, and you have about {left:.0f}h free."}
