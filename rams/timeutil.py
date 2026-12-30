"""Single source of truth for "now", "today" and deadline interpretation in RAMS."""
from __future__ import annotations

import logging
import os
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from rams import accounts

logger = logging.getLogger(__name__)
DAY_MINUTES = 24 * 60


def _system_timezone() -> tzinfo:
    """The computer's zone, by IANA name when available so DST stays correct."""
    path = os.path.realpath("/etc/localtime")
    if "zoneinfo/" in path:
        try:
            return ZoneInfo(path.split("zoneinfo/", 1)[1])
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return datetime.now().astimezone().tzinfo or timezone.utc


def get_configured_timezone() -> tzinfo:
    """The student's zone: from their browser on the website, else RAMS_TIMEZONE, else this computer's."""
    name = accounts.timezone_name()
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("'%s' is not a valid time zone; using the system zone.", name)
    return _system_timezone()


def now_local() -> datetime:
    return datetime.now(get_configured_timezone())


def today_local() -> date:
    return now_local().date()


def due_moment(due: Optional[str], tz: Optional[tzinfo] = None) -> Optional[datetime]:
    """The local instant work must be finished by. A bare date means the end of that day."""
    if not due:
        return None
    tz = tz or get_configured_timezone()
    try:
        if "T" in due:
            parsed = datetime.fromisoformat(due.replace("Z", "+00:00"))
            return (parsed.replace(tzinfo=tz) if parsed.tzinfo is None else parsed.astimezone(tz))
        day = datetime.strptime(due, "%Y-%m-%d") + timedelta(days=1)
        return day.replace(tzinfo=tz)
    except ValueError:
        return None


def due_day_and_cutoff(due: Optional[str], tz: Optional[tzinfo] = None) -> Tuple[Optional[date], int]:
    """(local due date, last usable minute on that date)."""
    moment = due_moment(due, tz)
    if moment is None:
        return None, DAY_MINUTES
    if "T" not in due:
        return (moment - timedelta(days=1)).date(), DAY_MINUTES
    return moment.date(), moment.hour * 60 + moment.minute
