"""How long work really takes this student, compared with their own guesses."""
from __future__ import annotations

from statistics import median
from typing import Any, Dict

from rams.db import get_db

NEEDED = 3   # finished tasks before RAMS draws a conclusion
RECENT = 20


def get_pace(db_path=None) -> Dict[str, Any]:
    """factor 1.5 means work takes one and a half times the estimate. The median ignores one odd task."""
    with get_db(db_path) as conn:
        rows = conn.execute(
            "SELECT actual_minutes * 1.0 / estimated_minutes AS ratio FROM tasks WHERE status = 'completed' "
            "AND actual_minutes IS NOT NULL AND estimated_minutes IS NOT NULL ORDER BY updated_at DESC, id DESC LIMIT ?;", (RECENT,)).fetchall()
    known = len(rows) >= NEEDED
    factor = round(min(4.0, max(0.25, median(r["ratio"] for r in rows))), 1) if known else 1.0
    return {"factor": factor, "count": len(rows), "known": known}


def adjust(minutes: int, factor: float) -> int:
    """Rounded up to 5 minutes, so a plan never shows odd lengths."""
    return minutes if factor == 1.0 else max(5, -(-round(minutes * factor) // 5) * 5)
