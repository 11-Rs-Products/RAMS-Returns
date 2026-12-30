"""Turns a calendar file into classes, events and deadlines, and saves what the student approves.

Every reader returns the same shape, so the review screen does not care where it came from:
{"classes": [...], "events": [...], "tasks": [...]}
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from rams.services import availability, tasks
from rams.timeutil import get_configured_timezone, today_local

DAYS = availability.ORDERED_WEEKDAYS
_CODES = dict(zip(("MO", "TU", "WE", "TH", "FR", "SA", "SU"), DAYS))
_REPEATS = 3  # the same slot on this many upcoming weeks is a weekly class


def empty() -> Dict[str, List[Dict[str, Any]]]:
    return {"classes": [], "events": [], "tasks": []}


# ── Calendar files ──────────────────────────────────────────────────────

def stamp(params: str, value: str) -> Tuple[datetime, bool]:
    """(time in the zone the file names, if any; is it a whole day)."""
    if re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value, "%Y%m%d"), True
    parsed = datetime.strptime(value.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    zone = re.search(r"TZID=\"?([^;:\"]+)", params)
    if value.endswith("Z"):
        return parsed.replace(tzinfo=timezone.utc), False
    if zone:
        try:
            return parsed.replace(tzinfo=ZoneInfo(zone.group(1))), False
        except (KeyError, ValueError, OSError):
            pass  # an unknown zone name: read the time as written
    return parsed, False


def local(when: datetime) -> datetime:
    return when.astimezone(get_configured_timezone()).replace(tzinfo=None) if when.tzinfo else when


def moment(params: str, value: str) -> Tuple[datetime, bool]:
    """(local time, is it a whole day)."""
    parsed, whole_day = stamp(params, value)
    return local(parsed), whole_day


def length(value: str) -> timedelta:
    match = re.fullmatch(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:\d+S)?)?", value)
    weeks, days, hours, minutes = (int(g or 0) for g in match.groups()) if match else (0, 0, 0, 0)
    return timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes)


def event_fields(text: str) -> List[Dict[str, List[Tuple[str, str]]]]:
    """Each event as {field: [(parameters, value), ...]}."""
    events = []
    text = re.sub(r"\r?\n[ \t]", "", text)  # long lines are folded
    for block in re.findall(r"BEGIN:VEVENT\r?\n(.*?)END:VEVENT", text, re.S):
        fields: Dict[str, List[Tuple[str, str]]] = {}
        block = re.sub(r"BEGIN:VALARM.*?END:VALARM", "", block, flags=re.S)
        for line in block.splitlines():
            match = re.match(r"([A-Z-]+)((?:;[^:\"]*(?:\"[^\"]*\")?)*):(.*)", line)
            if match:
                fields.setdefault(match.group(1), []).append((match.group(2), match.group(3).strip()))
        events.append(fields)
    return events


def event_name(fields: Dict[str, List[Tuple[str, str]]]) -> str:
    return re.sub(r"\\([,;\\])", r"\1", fields.get("SUMMARY", [("", "")])[0][1].replace("\\n", " ")).strip()


def parse_ics(text: str) -> Dict[str, List[Dict[str, Any]]]:
    if "BEGIN:VCALENDAR" not in text:
        raise ValueError("This is not a calendar file.")
    result, single = empty(), []
    today = today_local()
    for every in event_fields(text):
        fields = {key: values[0] for key, values in every.items()}
        name = event_name(every)
        if not name or "DTSTART" not in fields or fields.get("STATUS", ("", ""))[1] == "CANCELLED":
            continue
        try:
            start, whole_day = moment(*fields["DTSTART"])
            if "DTEND" in fields:
                end = moment(*fields["DTEND"])[0]
            else:
                end = start + length(fields.get("DURATION", ("", ""))[1])
            rule = dict(p.split("=", 1) for p in fields.get("RRULE", ("", ""))[1].split(";") if "=" in p)
            until = moment("", rule["UNTIL"])[0].date() if rule.get("UNTIL") else None
        except ValueError:
            continue
        if rule.get("FREQ") in ("WEEKLY", "DAILY") and not whole_day:
            if until and until < today:
                continue
            days = DAYS if rule["FREQ"] == "DAILY" else \
                [_CODES[c] for c in rule.get("BYDAY", "").split(",") if c in _CODES] or [DAYS[start.weekday()]]
            result["classes"].append(_class(name, days, start, end))
        elif start.date() < today:
            continue
        elif whole_day or end <= start:  # Moodle, Canvas and Google export deadlines like this
            result["tasks"].append({"title": name, "due_date": start.date().isoformat(), "hours": 2.0, "priority": "medium"})
        else:
            single.append((name, start, end))

    # Some universities export every lecture of the term separately.
    slots = defaultdict(list)
    for name, start, end in single:
        slots[(name, start.weekday(), f"{start:%H:%M}", f"{end:%H:%M}")].append((start, end))
    for (name, weekday, _, _), times in slots.items():
        if len(times) >= _REPEATS:
            result["classes"].append(_class(name, [DAYS[weekday]], *times[0]))
        else:
            result["events"] += [{"name": name, "date": s.date().isoformat(), "start_time": f"{s:%H:%M}",
                                  "end_time": f"{e:%H:%M}" if e.date() == s.date() else "23:59"} for s, e in times]
    return {**result, "classes": _merge_days(result["classes"])}


def _class(name: str, days: List[str], start: datetime, end: datetime) -> Dict[str, Any]:
    return {"name": name, "days": list(days), "start_time": f"{start:%H:%M}", "end_time": f"{end:%H:%M}", "category": "class"}


def _merge_days(classes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The same class at the same time on several days becomes one row."""
    merged: Dict[Tuple, Dict[str, Any]] = {}
    for c in classes:
        kept = merged.setdefault((c["name"].lower(), c["start_time"], c["end_time"]), {**c, "days": []})
        kept["days"] = [d for d in DAYS if d in kept["days"] or d in c["days"]]
    return list(merged.values())


# ── Saving ──────────────────────────────────────────────────────────────

def save(found: Dict[str, List[Dict[str, Any]]], db_path=None) -> Dict[str, Any]:
    """Saves the reviewed rows. A bad row is reported and does not stop the others."""
    result: Dict[str, Any] = {"classes": 0, "events": 0, "tasks": 0, "already_there": 0, "problems": []}
    taken = {(r["activity_name"].lower(), d, r["start_time"]) for r in availability.list_recurring_schedules(db_path=db_path) for d in r["days_list"]}
    booked = {(c["activity_name"].lower(), c["date"], c["start_time"]) for c in availability.list_one_time_commitments(db_path=db_path)}

    def add_class(row: Dict[str, Any]) -> bool:
        start = availability.parse_and_validate_time(row["start_time"])
        days = [d for d in availability.normalize_days_of_week(row["days"]) if (row["name"].strip().lower(), d, start) not in taken]
        if days:
            availability.create_recurring_schedule(row["name"], days, start, row["end_time"], row.get("category") or "class", db_path=db_path)
        return bool(days)

    def add_event(row: Dict[str, Any]) -> bool:
        start = availability.parse_and_validate_time(row["start_time"])
        if (row["name"].strip().lower(), str(row["date"]), start) in booked:
            return False
        availability.create_one_time_commitment(row["name"], str(row["date"]), start, row["end_time"], db_path=db_path)
        return True

    def add_task(row: Dict[str, Any]) -> bool:
        hours = float(row.get("hours") or 1)
        due = row.get("due_date")
        created = tasks.create_task(row["title"], due_at=str(due) if due else None, priority=row.get("priority") or "medium",
                                    estimated_minutes=max(15, round(hours * 60)), db_path=db_path)
        return not created.get("is_duplicate")

    for kind, add in (("classes", add_class), ("events", add_event), ("tasks", add_task)):
        for row in found.get(kind, []):
            try:
                if add(row):
                    result[kind] += 1
                else:
                    result["already_there"] += 1
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                result["problems"].append(f"{row.get('name') or row.get('title') or 'A row without a name'}: {exc}")
    return result


def usable_date(value: Any) -> Optional[str]:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return None
