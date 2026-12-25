"""Export a study plan as an iCalendar file (RFC 5545)."""
from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from typing import Any, Dict, Optional

from rams.timeutil import get_configured_timezone


def _escape(text: str) -> str:
    return (text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n"))


def _fold(line: str) -> str:
    """Lines may not exceed 75 bytes; continuations start with a space."""
    out, current = [], ""
    for ch in line:
        if len((current + ch).encode("utf-8")) > 75:
            out.append(current)
            current = " "
        current += ch
    return "\r\n".join(out + [current])


def plan_to_ics(plan: Dict[str, Any], tz: Optional[tzinfo] = None) -> str:
    tz = tz or get_configured_timezone()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def utc(day: str, clock: str) -> str:
        local = datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M").replace(tzinfo=tz)
        return local.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//RAMS//Study Plan//EN", "CALSCALE:GREGORIAN"]
    for s in plan.get("sessions", []):
        if s.get("status", "scheduled") != "scheduled":
            continue
        lines += ["BEGIN:VEVENT", f"UID:rams-session-{s['id']}@rams.local", f"DTSTAMP:{stamp}",
                  f"DTSTART:{utc(s['date'], s['start_time'])}", f"DTEND:{utc(s['date'], s['end_time'])}",
                  f"SUMMARY:{_escape('Study: ' + (s.get('task_title') or 'Session'))}"]
        if s.get("notes"):
            lines.append(f"DESCRIPTION:{_escape(s['notes'])}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"
