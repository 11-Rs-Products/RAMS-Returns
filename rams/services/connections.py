"""Everything outside this student's own database that RAMS writes to or reads from for them."""
from __future__ import annotations

from rams.services import calendar_sync, google_calendar, phone, shared_teams


def end_all() -> None:
    """Before erasing or deleting an account: a connection left open would bring data back, or keep sending it out."""
    calendar_sync.disconnect()  # waits for a sync that is running
    google_calendar.disconnect()
    phone.disconnect()
    shared_teams.leave_all()
