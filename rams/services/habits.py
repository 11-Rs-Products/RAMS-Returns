"""When and how much a student likes to study. Every plan, time check and "what now" answer follows this."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Tuple

from rams.db import get_db
from rams.services.availability import ORDERED_WEEKDAYS, normalize_days_of_week
from rams.services.settings import get_settings, save_settings

KEYS = ("study_start", "study_end", "study_hours", "session_minutes", "break_minutes", "days_off")
DAY = 24 * 60


def _minutes(clock: str) -> int:
    moment = datetime.strptime(str(clock).strip(), "%H:%M")
    return moment.hour * 60 + moment.minute


def get_habits(db_path=None) -> Dict[str, Any]:
    settings = get_settings(db_path)
    return {key: settings[key] for key in KEYS}


def are_set(db_path=None) -> bool:
    """Has the student ever told RAMS how they study?"""
    with get_db(db_path) as conn:
        return conn.execute(f"SELECT 1 FROM app_settings WHERE key IN ({','.join('?' * len(KEYS))}) LIMIT 1;", KEYS).fetchone() is not None


def save_habits(changes: Dict[str, Any], db_path=None) -> Dict[str, Any]:
    """Checks and saves some or all habits. Returns all of them."""
    unknown = set(changes) - set(KEYS)
    if unknown:
        raise ValueError(f"Unknown study habit: {', '.join(sorted(unknown))}.")
    new = {**get_habits(db_path), **changes}
    for key in ("study_start", "study_end"):
        try:
            minutes = _minutes(new[key])
        except ValueError:
            raise ValueError(f"'{new[key]}' is not a time. Use HH:MM, such as 18:30.")
        new[key] = f"{minutes // 60:02d}:{minutes % 60:02d}"
    if new["study_start"] == new["study_end"]:
        raise ValueError("Your study hours need to start and end at different times.")
    for key, name, low, high in (("study_hours", "Study per day (hours)", 0.5, 16), ("session_minutes", "A session (minutes)", 15, 240),
                                 ("break_minutes", "A break (minutes)", 0, 120)):
        if isinstance(new[key], bool) or not isinstance(new[key], (int, float)) or not low <= new[key] <= high:
            raise ValueError(f"{name} must be between {low:g} and {high:g}.")
    if str(new["days_off"]).strip().lower() in ("none", "no", "[]"):
        new["days_off"] = []
    new["days_off"] = normalize_days_of_week(new["days_off"]) if new["days_off"] else []
    if len(new["days_off"]) == 7:
        raise ValueError("Leave at least one day for studying.")
    save_settings({key: new[key] for key in KEYS if key in changes}, db_path)
    return new


def study_windows(weekday: int, habits: Dict[str, Any]) -> List[Tuple[int, int]]:
    """
    Study hours on one calendar day (0 is Monday), in the order they should be filled.
    Hours that run past midnight belong to the evening they began on, so a free Saturday also frees the early hours of Sunday.
    """
    start, end = _minutes(habits["study_start"]), _minutes(habits["study_end"])
    works = ORDERED_WEEKDAYS[weekday] not in habits["days_off"]
    if start < end:
        return [(start, end)] if works else []
    night_before = ORDERED_WEEKDAYS[weekday - 1] not in habits["days_off"]
    return ([(start, DAY)] if works else []) + ([(0, end)] if night_before and end else [])


def describe(habits: Dict[str, Any]) -> str:
    off = [d.capitalize() + "s" for d in habits["days_off"]]
    return (f"{habits['study_start']} to {habits['study_end']}, up to {habits['study_hours']:g}h a day in sessions of up to {habits['session_minutes']} minutes"
            + (f", no {', '.join(off)}" if off else ""))


def suggested(db_path=None) -> Dict[str, Any]:
    """What the form starts with. The built-in values are outer limits, so a first-time student sees a more ordinary day."""
    habits = get_habits(db_path)
    return habits if are_set(db_path) else {**habits, "study_start": "09:00", "study_end": "22:00", "study_hours": 4.0}
