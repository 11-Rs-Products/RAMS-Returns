"""
Planning Service — RAMS Intelligent Weekly Planner.

Responsibilities
----------------
1. Retrieve pending tasks (via task_service) and their deadlines/priorities.
2. Retrieve the student's blocked time (via availability_service):
   - Recurring weekly routines (classes, sleep, gym, ...).
   - One-time commitments (specific dates).
3. Calculate free study windows per day for a given date range.
4. Allocate tasks into those windows using a priority-aware greedy algorithm:
   - Tasks sorted by (urgency, priority, in-progress first, effort).
   - Large tasks split into configurable session chunks.
   - Never schedule during blocked time or past a task's deadline.
   - Leave a configurable buffer between sessions.
5. Persist the resulting plan and sessions to SQLite.
6. Support plan management: view, activate, archive, move sessions, complete
   sessions, remove sessions -- without touching task.status.

Algorithm overview
------------------
`_allocate` is a pure function. For each day that is not in the past it:
  a. Merges blocked time (routine, commitments, carried-over sessions) into free windows.
  b. Walks tasks in order, placing sessions in the earliest window that fits each one.
     A window too small for one task stays available to the others.
  c. Stops at the task's deadline. Overdue work is still scheduled, first.
`_best_allocation` runs it deadline-first and priority-first and keeps the better result.

Honest overload reporting
--------------------------
If not all tasks fit before their deadlines, collect the unscheduled tasks
and return them in the plan summary with a clear overload warning.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from rams.db import get_db
from rams.services.tasks import list_tasks
from rams.services.habits import get_habits, study_windows
from rams.services.pace import adjust, get_pace
from rams.services.settings import DEFAULTS, get_settings
from rams.timeutil import DAY_MINUTES, due_day_and_cutoff, due_moment, now_local
from rams.services.availability import (
    list_recurring_schedules,
    list_one_time_commitments,
    ORDERED_WEEKDAYS,
    get_daily_availability,
    times_overlap,
)

# ---------------------------------------------------------------------------
# Configurable defaults
# ---------------------------------------------------------------------------

DAY_START_HOUR = 7    # 07:00
DAY_END_HOUR   = 23   # 23:00

SESSION_MIN_MINUTES     = 30
SESSION_MAX_MINUTES     = 90
SESSION_DEFAULT_MINUTES = 60

BREAK_BETWEEN_SESSIONS_MINUTES = 15
MAX_STUDY_HOURS_PER_DAY        = 8

PRIORITY_WEIGHT = {"high": 0, "medium": 1, "low": 2}

# (start_minute, end_minute) where minute is minutes from midnight
Interval = Tuple[int, int]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _hhmm_to_min(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def _min_to_hhmm(minutes: int) -> str:
    minutes = max(0, min(minutes, 23 * 60 + 59))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _merge_intervals(intervals: List[Interval]) -> List[Interval]:
    if not intervals:
        return []
    sorted_iv = sorted(intervals)
    merged: List[Interval] = [sorted_iv[0]]
    for start, end in sorted_iv[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _free_windows(
    blocked: List[Interval],
    day_start: int,
    day_end: int,
    min_window: int,
) -> List[Interval]:
    merged_blocked = _merge_intervals(blocked)
    free: List[Interval] = []
    cursor = day_start
    for b_start, b_end in merged_blocked:
        b_start = min(b_start, day_end)  # something later in the day must not stretch the last window
        if b_start > cursor and (b_start - cursor) >= min_window:
            free.append((cursor, b_start))
        cursor = max(cursor, b_end)
    if day_end > cursor and (day_end - cursor) >= min_window:
        free.append((cursor, day_end))
    return free


def _get_blocked_for_date(
    target_date_str: str,
    recurring: List[Dict],
    commitments: List[Dict],
) -> List[Interval]:
    dt = datetime.strptime(target_date_str, "%Y-%m-%d")
    weekday_name = ORDERED_WEEKDAYS[dt.weekday()]
    blocked: List[Interval] = []
    for r in recurring:
        days_list = [d.strip() for d in r["days_of_week"].split(",")]
        if weekday_name in days_list:
            blocked.append((_hhmm_to_min(r["start_time"]), _hhmm_to_min(r["end_time"])))
    for c in commitments:
        if c["date"] == target_date_str:
            blocked.append((_hhmm_to_min(c["start_time"]), _hhmm_to_min(c["end_time"])))
    return blocked


def _time_use(date_from: str, date_to: str, db_path: Optional[os.PathLike] = None) -> Dict:
    """What fills the student's time: things to plan around, and hours they set aside for study."""
    routine = list_recurring_schedules(db_path=db_path)
    events = list_one_time_commitments(date_from=date_from, date_to=date_to, db_path=db_path, treat_as=("busy", "study"))
    return {
        "recurring": [r for r in routine if r["category"] != "study"],
        "commitments": [c for c in events if c["treat_as"] == "busy"],
        "study_time": ([r for r in routine if r["category"] == "study"], [c for c in events if c["treat_as"] == "study"]),
    }


def _open_hours(day: date, habits: Dict, study_hours: List[Interval]) -> List[Interval]:
    """The student's study hours on a day plus any time they set aside for study, in the order to fill them."""
    windows = study_windows(day.weekday(), habits)
    first = min((s for s, _ in windows[:1]), default=0)
    # With hours such as 18:00 to 02:00, the evening comes before the small hours of the same date.
    return sorted(_merge_intervals(windows + study_hours), key=lambda w: (w[1] <= first, w[0]))


def _habit_options(db_path: Optional[os.PathLike] = None) -> Dict:
    habits = get_habits(db_path)
    return {"habits": habits, "session_max": habits["session_minutes"], "break_minutes": habits["break_minutes"],
            "max_day_minutes": int(habits["study_hours"] * 60)}


def _task_urgency_key(task: Dict, now: datetime, deadline_first: bool = False) -> Tuple:
    """Sort key: overdue, due within a day, due within a week, later, undated."""
    prio_w  = PRIORITY_WEIGHT.get(task.get("priority", "medium"), 1)
    in_prog = 0 if task.get("status") == "in_progress" else 1
    effort  = task.get("estimated_minutes") or SESSION_DEFAULT_MINUTES
    moment = due_moment(task.get("due_at"), now.tzinfo)
    if moment is None:
        return (4, prio_w, 0.0, in_prog, -effort)
    days = (moment - now).total_seconds() / 86400
    bucket = 0 if days < 0 else 1 if days < 1 else 2 if days <= 7 else 3
    if deadline_first:
        return (bucket, days, prio_w, in_prog, -effort)
    return (bucket, prio_w, days, in_prog, -effort)


def _allocate(
    tasks: List[Dict],
    remaining: Dict[int, int],
    start: date,
    days: int,
    now: datetime,
    recurring: List[Dict],
    commitments: List[Dict],
    session_max: int = SESSION_MAX_MINUTES,
    session_min: int = SESSION_MIN_MINUTES,
    break_minutes: int = BREAK_BETWEEN_SESSIONS_MINUTES,
    max_day_minutes: int = MAX_STUDY_HOURS_PER_DAY * 60,
    habits: Optional[Dict] = None,
    fixed: Optional[List[Dict]] = None,
    used_today: int = 0,
    study_time: Tuple[List[Dict], List[Dict]] = ((), ()),
) -> Tuple[List[Dict], int, Dict[int, int]]:
    """
    Pure scheduler: no database access, so it can also answer "what if" questions.
    `tasks` must already be in the order they should be placed.
    Each day, the hours in `study_time` are filled before any other free time.
    Returns (sessions, available minutes, minutes still unplaced per task).
    """
    left = dict(remaining)
    habits = habits or DEFAULTS
    session_min = min(session_min, session_max)
    sessions: List[Dict] = []
    available = 0
    for offset in range(days):
        current = start + timedelta(days=offset)
        if current < now.date():
            continue
        day_str = current.isoformat()
        first_minute, used = 0, 0
        if current == now.date():
            # Round up to the next quarter hour so nothing is planned in the past.
            first_minute = -(-(now.hour * 60 + now.minute + 1) // 15) * 15
            used = used_today
        blocked = _get_blocked_for_date(day_str, recurring, commitments)
        day_fixed = [f for f in (fixed or []) if f["date"] == day_str]
        for f in day_fixed:
            blocked.append((_hhmm_to_min(f["start_time"]) - break_minutes, _hhmm_to_min(f["end_time"]) + break_minutes))
            used += f["duration_minutes"]
        study_hours = _merge_intervals(_get_blocked_for_date(day_str, *study_time))
        free = [w for s, e in _open_hours(current, habits, study_hours) for w in _free_windows(blocked, max(first_minute, s), e, 1)]
        usable = sum(e - s for s, e in free if e - s >= session_min)
        available += max(0, min(usable, max_day_minutes - used))

        for task in tasks:
            tid = task["id"]
            if left.get(tid, 0) <= 0:
                continue
            due_date, cutoff = due_day_and_cutoff(task.get("due_at"), now.tzinfo)
            moment = due_moment(task.get("due_at"), now.tzinfo)
            overdue = moment is not None and moment <= now
            limit = DAY_MINUTES
            if due_date and not overdue:
                if due_date < current:
                    continue
                if due_date == current:
                    limit = cutoff
            while left[tid] > 0:
                chosen = [(max(b, s), min(e, x)) for b, x in study_hours for s, e in free if max(b, s) < min(e, x)]
                # A short task needs only its own length; it must not consume the window otherwise.
                need = min(session_min, left[tid])
                begin, room = next(((b, r) for b, e in chosen + free
                                    if (r := min(min(e, limit) - b, max_day_minutes - used, session_max)) >= need), (0, 0))
                if not room:
                    break
                length = min(left[tid], room)
                leftover = left[tid] - length
                if 0 < leftover < session_min and length - (session_min - leftover) >= session_min:
                    length -= session_min - leftover  # avoid leaving an unusably small tail
                sessions.append({
                    "task_id": tid,
                    "task_title": task["title"],
                    "date": day_str,
                    "start_time": _min_to_hhmm(begin),
                    "end_time": _min_to_hhmm(begin + length),
                    "duration_minutes": length,
                    "notes": (
                        f"Task priority: {task['priority']}. Due: {due_date or 'No deadline'}."
                        + (" OVERDUE." if overdue else "")
                    ),
                })
                left[tid] -= length
                used += length
                gap = (begin - break_minutes, begin + length + break_minutes)
                free = [(s, e) for a, b in free for s, e in ((a, min(b, gap[0])), (max(a, gap[1]), b)) if s < e]
    return sessions, available, left


def _best_allocation(tasks: List[Dict], remaining: Dict[int, int], start: date, days: int,
                     now: datetime, **options) -> Tuple[List[Dict], int, Dict[int, int]]:
    """Tries deadline-first and priority-first; keeps whichever leaves less important work undone."""
    weight = {"high": 3, "medium": 2, "low": 1}
    best = None
    for deadline_first in (True, False):
        order = sorted(tasks, key=lambda t: _task_urgency_key(t, now, deadline_first))
        result = _allocate(order, remaining, start, days, now, **options)
        cost = sum(result[2].get(t["id"], 0) * weight.get(t["priority"], 2) for t in tasks)
        if best is None or cost < best[0]:
            best = (cost, result)
    return best[1]


def _open_tasks_and_remaining(db_path: Optional[os.PathLike] = None) -> Tuple[List[Dict], Dict[int, int]]:
    """Unfinished tasks and the minutes still needed, after subtracting completed sessions."""
    tasks = [t for t in list_tasks(status="all", limit=1000, db_path=db_path) if t["status"] != "completed"]
    with get_db(db_path) as conn:
        done = {r["task_id"]: r["m"] for r in conn.execute(
            "SELECT task_id, SUM(duration_minutes) AS m FROM study_sessions "
            "WHERE status = 'completed' AND task_id IS NOT NULL GROUP BY task_id;")}
    factor = get_pace(db_path)["factor"] if get_settings(db_path)["use_pace"] else 1.0
    return tasks, {
        t["id"]: max(0, adjust(t.get("estimated_minutes") or SESSION_DEFAULT_MINUTES, factor) - done.get(t["id"], 0))
        for t in tasks
    }


def _accepted_minutes_before(day: date, now: datetime, db_path: Optional[os.PathLike] = None) -> Dict[int, int]:
    """Minutes per task in accepted sessions still to come before a day."""
    with get_db(db_path) as conn:
        rows = conn.execute(
            "SELECT s.task_id, s.date, s.end_time, s.duration_minutes FROM study_sessions s "
            "JOIN study_plans p ON p.id = s.plan_id "
            "WHERE p.status = 'active' AND s.status = 'scheduled' AND s.task_id IS NOT NULL AND s.date < ?;",
            (day.isoformat(),)).fetchall()
    minutes: Dict[int, int] = {}
    for r in rows:
        if not _is_past(r, now):
            minutes[r["task_id"]] = minutes.get(r["task_id"], 0) + r["duration_minutes"]
    return minutes


def _completed_minutes_on(day: str, db_path: Optional[os.PathLike] = None) -> int:
    with get_db(db_path) as conn:
        return conn.execute(
            "SELECT COALESCE(SUM(duration_minutes), 0) FROM study_sessions WHERE status = 'completed' AND date = ?;",
            (day,)).fetchone()[0]


def _resolve_week_start(value: Optional[str], today: date) -> date:
    this_monday = today - timedelta(days=today.weekday())
    if not value or not str(value).strip():
        return today + timedelta(days=(7 - today.weekday()) % 7)
    word = str(value).strip().lower()
    if word in ("this", "this week", "current", "current week"):
        return this_monday
    if word in ("next", "next week"):
        return this_monday + timedelta(days=7)
    try:
        day = datetime.strptime(word, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"Invalid week_start_date '{value}'. Use 'this week', 'next week' or YYYY-MM-DD.")
    monday = day - timedelta(days=day.weekday())
    if monday < this_monday:
        raise ValueError(f"The week of {monday} is already over.")
    return monday


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def _save_plan(
    week_start: str,
    week_end: str,
    total_available_minutes: int,
    total_scheduled_minutes: int,
    unscheduled_task_ids: List[int],
    overload_warning: Optional[str],
    db_path: Optional[os.PathLike] = None,
    replaces_status: str = "active",
) -> int:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE study_plans SET status = 'archived', updated_at = ? "
            "WHERE week_start = ? AND status = ?;",
            (now, week_start, replaces_status),
        )
        cur = conn.execute(
            """
            INSERT INTO study_plans (
                week_start, week_end, status,
                total_available_minutes, total_scheduled_minutes,
                unscheduled_task_ids, overload_warning,
                generated_at, updated_at
            ) VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?);
            """,
            (
                week_start, week_end,
                total_available_minutes, total_scheduled_minutes,
                json.dumps(unscheduled_task_ids),
                overload_warning,
                now, now,
            ),
        )
        return cur.lastrowid


def _save_sessions(
    plan_id: int,
    sessions: List[Dict],
    db_path: Optional[os.PathLike] = None,
) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_db(db_path) as conn:
        for s in sessions:
            conn.execute(
                """
                INSERT INTO study_sessions (
                    plan_id, task_id, date, start_time, end_time,
                    duration_minutes, notes, status, is_manual,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?);
                """,
                (
                    plan_id,
                    s.get("task_id"),
                    s["date"],
                    s["start_time"],
                    s["end_time"],
                    s["duration_minutes"],
                    s.get("notes"),
                    1 if s.get("is_manual") else 0,
                    now, now,
                ),
            )


# ---------------------------------------------------------------------------
# Public plan management functions
# ---------------------------------------------------------------------------

def get_plan(plan_id: int, db_path: Optional[os.PathLike] = None) -> Optional[Dict]:
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM study_plans WHERE id = ?;", (plan_id,)
        ).fetchone()
        if not row:
            return None
        plan = dict(row)
        sessions = conn.execute(
            "SELECT ss.*, t.title AS task_title FROM study_sessions ss LEFT JOIN tasks t ON t.id = ss.task_id "
            "WHERE ss.plan_id = ? ORDER BY ss.date, ss.start_time;",
            (plan_id,),
        ).fetchall()
        plan["sessions"] = [dict(s) for s in sessions]
        plan["unscheduled_task_ids"] = json.loads(plan.get("unscheduled_task_ids") or "[]")
        return plan


def get_active_plan(db_path: Optional[os.PathLike] = None) -> Optional[Dict]:
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM study_plans WHERE status = 'active' ORDER BY generated_at DESC, id DESC LIMIT 1;"
        ).fetchone()
        if not row:
            row = conn.execute(
                "SELECT * FROM study_plans WHERE status = 'draft' ORDER BY generated_at DESC, id DESC LIMIT 1;"
            ).fetchone()
        if not row:
            return None
        plan = dict(row)
        sessions = conn.execute(
            "SELECT ss.*, t.title AS task_title FROM study_sessions ss LEFT JOIN tasks t ON t.id = ss.task_id "
            "WHERE ss.plan_id = ? ORDER BY ss.date, ss.start_time;",
            (plan["id"],),
        ).fetchall()
        plan["sessions"] = [dict(s) for s in sessions]
        plan["unscheduled_task_ids"] = json.loads(plan.get("unscheduled_task_ids") or "[]")
        return plan


def get_plan_covering(day: str, db_path: Optional[os.PathLike] = None) -> Optional[Dict]:
    """The accepted plan for the week containing `day`, else the newest draft for that week."""
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT id FROM study_plans WHERE week_start <= ? AND week_end >= ? AND status != 'archived' "
            "ORDER BY status = 'active' DESC, id DESC LIMIT 1;", (day, day)).fetchone()
    return get_plan(row["id"], db_path=db_path) if row else None


def get_proposal(day: str, db_path: Optional[os.PathLike] = None) -> Optional[Dict]:
    """The draft waiting for approval for the week containing `day`, with what it would change."""
    with get_db(db_path) as conn:
        row = conn.execute("SELECT id FROM study_plans WHERE week_start <= ? AND week_end >= ? AND status = 'draft' "
                           "ORDER BY id DESC LIMIT 1;", (day, day)).fetchone()
    if not row:
        return None
    draft = get_plan(row["id"], db_path=db_path)
    current = get_plan_covering(day, db_path=db_path)

    def upcoming(plan: Dict) -> Dict[Tuple, Dict]:
        return {(s["task_id"], s["date"], s["start_time"], s["end_time"]): s
                for s in plan["sessions"] if s["status"] == "scheduled"}
    before = upcoming(current) if current and current["status"] == "active" else {}
    after = upcoming(draft)
    draft["added"] = [s for slot, s in after.items() if slot not in before]
    draft["removed"] = [s for slot, s in before.items() if slot not in after]
    return draft


def list_plans(
    status: Optional[str] = None,
    db_path: Optional[os.PathLike] = None,
) -> List[Dict]:
    sql = "SELECT * FROM study_plans"
    params: List = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY generated_at DESC, id DESC LIMIT 20;"
    with get_db(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            d["unscheduled_task_ids"] = json.loads(d.get("unscheduled_task_ids") or "[]")
            results.append(d)
        return results


def activate_plan(plan_id: int, db_path: Optional[os.PathLike] = None) -> Dict:
    with get_db(db_path) as conn:
        plan = conn.execute(
            "SELECT * FROM study_plans WHERE id = ?;", (plan_id,)
        ).fetchone()
        if not plan:
            raise ValueError(f"Study plan #{plan_id} not found.")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            "UPDATE study_plans SET status = 'archived', updated_at = ? "
            "WHERE week_start = ? AND id != ? AND status != 'archived';",
            (now, plan["week_start"], plan_id),
        )
        conn.execute(
            "UPDATE study_plans SET status = 'active', updated_at = ? WHERE id = ?;",
            (now, plan_id),
        )
        return {"success": True, "plan_id": plan_id, "message": f"Plan #{plan_id} is now active."}


def archive_plan(plan_id: int, db_path: Optional[os.PathLike] = None) -> None:
    """Discards a proposal without touching the accepted plan."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_db(db_path) as conn:
        conn.execute("UPDATE study_plans SET status = 'archived', updated_at = ? WHERE id = ? AND status = 'draft';", (now, plan_id))


def get_session(session_id: int, db_path: Optional[os.PathLike] = None) -> Optional[Dict]:
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM study_sessions WHERE id = ?;", (session_id,)
        ).fetchone()
        return dict(row) if row else None


def complete_session(session_id: int, db_path: Optional[os.PathLike] = None) -> Dict:
    """
    Marks a study session as completed.
    IMPORTANT: Does NOT mark the underlying task as completed -- those are separate concerns.
    """
    session = get_session(session_id, db_path=db_path)
    if not session:
        raise ValueError(f"Study session #{session_id} not found.")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE study_sessions SET status = 'completed', updated_at = ? WHERE id = ?;",
            (now, session_id),
        )
        conn.execute(
            "UPDATE study_plans SET manually_edited = 1, updated_at = ? WHERE id = ?;",
            (now, session["plan_id"]),
        )
    return {
        "success": True,
        "session_id": session_id,
        "message": (
            f"Study session #{session_id} marked as completed. "
            "Note: this does not automatically complete the underlying task."
        ),
    }


def remove_session(
    session_id: int,
    confirmed: bool = False,
    db_path: Optional[os.PathLike] = None,
) -> Dict:
    session = get_session(session_id, db_path=db_path)
    if not session:
        raise ValueError(f"Study session #{session_id} not found.")
    if not confirmed:
        return {
            "success": False,
            "confirmation_required": True,
            "session_id": session_id,
            "message": f"Remove the study session on {session['date']} at {session['start_time']}?",
        }
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_db(db_path) as conn:
        conn.execute("DELETE FROM study_sessions WHERE id = ?;", (session_id,))
        conn.execute(
            "UPDATE study_plans SET manually_edited = 1, updated_at = ? WHERE id = ?;",
            (now, session["plan_id"]),
        )
    return {"success": True, "session_id": session_id, "message": f"Session #{session_id} removed from plan."}


def move_session(
    session_id: int,
    new_date: str,
    new_start_time: str,
    new_end_time: str,
    db_path: Optional[os.PathLike] = None,
) -> Dict:
    from rams.services.availability import parse_and_validate_date, parse_and_validate_time, times_overlap
    session = get_session(session_id, db_path=db_path)
    if not session:
        raise ValueError(f"Study session #{session_id} not found.")
    norm_date  = parse_and_validate_date(new_date)
    norm_start = parse_and_validate_time(new_start_time)
    norm_end   = parse_and_validate_time(new_end_time)
    if norm_start >= norm_end:
        raise ValueError(f"Start time ({norm_start}) must be before end time ({norm_end}).")
    duration = _hhmm_to_min(norm_end) - _hhmm_to_min(norm_start)
    time_use = _time_use(norm_date, norm_date, db_path)
    clashes = [
        f"{_min_to_hhmm(b)}-{_min_to_hhmm(e)}"
        for b, e in _get_blocked_for_date(
            norm_date, time_use["recurring"], time_use["commitments"])
        if max(b, _hhmm_to_min(norm_start)) < min(e, _hhmm_to_min(norm_end))
    ]
    if clashes:
        raise ValueError(f"New slot overlaps with your routine or commitments: {', '.join(clashes)}")
    with get_db(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM study_sessions "
            "WHERE plan_id = ? AND date = ? AND id != ? AND status = 'scheduled';",
            (session["plan_id"], norm_date, session_id),
        ).fetchall()
        conflicts = [s for s in existing if times_overlap(norm_start, norm_end, s["start_time"], s["end_time"])]
        if conflicts:
            c_info = ", ".join(f"#{s['id']} {s['start_time']}-{s['end_time']}" for s in conflicts)
            raise ValueError(f"New slot overlaps with existing sessions: {c_info}")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            "UPDATE study_sessions "
            "SET date = ?, start_time = ?, end_time = ?, duration_minutes = ?, "
            "    is_manual = 1, updated_at = ? "
            "WHERE id = ?;",
            (norm_date, norm_start, norm_end, duration, now, session_id),
        )
        conn.execute(
            "UPDATE study_plans SET manually_edited = 1, updated_at = ? WHERE id = ?;",
            (now, session["plan_id"]),
        )
    return {
        "success": True,
        "session_id": session_id,
        "new_date": norm_date,
        "new_start_time": norm_start,
        "new_end_time": norm_end,
        "duration_minutes": duration,
        "message": f"Session #{session_id} moved to {norm_date} {norm_start}-{norm_end}.",
    }


# ---------------------------------------------------------------------------
# Core Planning Engine
# ---------------------------------------------------------------------------

def generate_weekly_plan(
    week_start_date: Optional[str] = None,
    session_max_minutes: Optional[int] = None,
    session_min_minutes: int = SESSION_MIN_MINUTES,
    break_minutes: Optional[int] = None,
    max_study_hours_per_day: Optional[float] = None,
    db_path: Optional[os.PathLike] = None,
    now: Optional[datetime] = None,
    fixed_sessions: Optional[List[Dict]] = None,
    keep_active_plan: bool = False,
) -> Dict:
    """
    Generates a weekly study plan and persists it.

    Parameters
    ----------
    week_start_date : 'this week', 'next week', or a date in the week (YYYY-MM-DD).
                      Defaults to the coming Monday. Past days are never planned.
    session_max_minutes, break_minutes, max_study_hours_per_day :
                      For this plan only. Left out, the student's saved study habits apply, as their study hours always do.
    session_min_minutes  : Minimum session length to place (default 30).
    now                  : Override the current local time (for tests).
    fixed_sessions       : Sessions to carry over unchanged, such as ones the student moved.
    keep_active_plan     : Leave the accepted plan active until the new one is approved.

    Returns
    -------
    Dict with: plan_id, week_start, week_end, sessions, summary.
    """
    now = now or now_local()
    ws = _resolve_week_start(week_start_date, now.date())
    we = ws + timedelta(days=6)
    week_start_str = ws.isoformat()
    week_end_str   = we.isoformat()

    schedulable_tasks, task_remaining = _open_tasks_and_remaining(db_path)
    estimate_used_up = [t["id"] for t in schedulable_tasks if task_remaining[t["id"]] == 0]
    open_ids = {t["id"] for t in schedulable_tasks}
    # Work already accepted for the days before this week must not be planned twice.
    for task_id, minutes in _accepted_minutes_before(ws, now, db_path).items():
        if task_id in task_remaining:
            task_remaining[task_id] = max(0, task_remaining[task_id] - minutes)
    fixed = [f for f in (fixed_sessions or []) if f.get("task_id") is None or f["task_id"] in open_ids]
    for f in fixed:
        if f.get("task_id") is not None:
            task_remaining[f["task_id"]] = max(0, task_remaining[f["task_id"]] - f["duration_minutes"])

    options = _habit_options(db_path)
    if session_max_minutes is not None:
        options["session_max"] = session_max_minutes
    if break_minutes is not None:
        options["break_minutes"] = break_minutes
    if max_study_hours_per_day is not None:
        options["max_day_minutes"] = int(max_study_hours_per_day * 60)

    placed, total_available_minutes, task_remaining = _best_allocation(
        schedulable_tasks, task_remaining, ws, 7, now,
        **_time_use(week_start_str, week_end_str, db_path),
        **options,
        session_min=session_min_minutes,
        fixed=fixed,
        used_today=_completed_minutes_on(now.date().isoformat(), db_path),
    )
    all_sessions = sorted(fixed + placed, key=lambda s: (s["date"], s["start_time"]))
    total_available_minutes += sum(f["duration_minutes"] for f in fixed)
    total_scheduled_minutes = sum(s["duration_minutes"] for s in all_sessions)

    # Overload detection
    unscheduled_ids: List[int] = [
        t["id"] for t in schedulable_tasks
        if task_remaining.get(t["id"], 0) > 0
    ]

    overload_warning: Optional[str] = None
    if unscheduled_ids:
        late, crowded = [], []
        for t in schedulable_tasks:
            if t["id"] in unscheduled_ids:
                due, _ = due_day_and_cutoff(t.get("due_at"), now.tzinfo)
                (late if due and now.date() <= due < ws else crowded).append(t)

        def names(items: List[Dict]) -> str:
            more = f" and {len(items) - 5} more" if len(items) > 5 else ""
            return ", ".join(f"'{t['title']}'" for t in items[:5]) + more

        parts = []
        if crowded:
            hours = round(sum(task_remaining[t["id"]] for t in crowded) / 60, 1)
            parts.append(f"{hours:g} hours of work does not fit before its deadline or the end of this week: {names(crowded)}. "
                         "Free up time, study longer each day, move a deadline or lower an estimate.")
        if late:
            parts.append(f"Due before this week starts, and not planned yet: {names(late)}. Plan the current week for these.")
        overload_warning = " ".join(parts)

    # Persist
    plan_id = _save_plan(
        week_start=week_start_str,
        week_end=week_end_str,
        total_available_minutes=total_available_minutes,
        total_scheduled_minutes=total_scheduled_minutes,
        unscheduled_task_ids=unscheduled_ids,
        overload_warning=overload_warning,
        db_path=db_path,
        replaces_status="draft" if keep_active_plan else "active",
    )
    _save_sessions(plan_id, all_sessions, db_path=db_path)

    task_count = len({s["task_id"] for s in all_sessions if s.get("task_id")})
    summary = {
        "plan_id":               plan_id,
        "week_start":            week_start_str,
        "week_end":              week_end_str,
        "total_available_hours": round(total_available_minutes / 60, 1),
        "total_scheduled_hours": round(total_scheduled_minutes / 60, 1),
        "sessions_count":        len(all_sessions),
        "tasks_scheduled_count": task_count,
        "tasks_not_scheduled":   unscheduled_ids,
        "overload_warning":      overload_warning,
        "estimate_used_up":      estimate_used_up,
        "status":                "draft",
    }

    return {
        "plan_id":    plan_id,
        "week_start": week_start_str,
        "week_end":   week_end_str,
        "sessions":   all_sessions,
        "summary":    summary,
    }


# ---------------------------------------------------------------------------
# Replanning, "what now" and what-if simulation
# ---------------------------------------------------------------------------

def _is_past(session: Dict, now: datetime) -> bool:
    return (session["date"], session["end_time"]) <= (now.date().isoformat(), now.strftime("%H:%M"))


def get_missed_sessions(db_path: Optional[os.PathLike] = None, now: Optional[datetime] = None) -> List[Dict]:
    """Sessions in this week's accepted plan that ended without being completed."""
    now = now or now_local()
    plan = get_plan_covering(now.date().isoformat(), db_path=db_path)
    if not plan or plan["status"] != "active":
        return []
    return [s for s in plan["sessions"] if s["status"] == "scheduled" and _is_past(s, now)]


def get_clashing_sessions(db_path: Optional[os.PathLike] = None, now: Optional[datetime] = None) -> List[Dict]:
    """Sessions still ahead in this week's accepted plan that now overlap a one-off commitment."""
    now = now or now_local()
    today = now.date().isoformat()
    plan = get_plan_covering(today, db_path=db_path)
    if not plan or plan["status"] != "active":
        return []
    busy = list_one_time_commitments(date_from=today, date_to=plan["week_end"], db_path=db_path)
    found = []
    for s in plan["sessions"]:
        if s["status"] == "scheduled" and s["date"] >= today and not _is_past(s, now):
            hit = next((c for c in busy if c["date"] == s["date"] and times_overlap(s["start_time"], s["end_time"], c["start_time"], c["end_time"])), None)
            if hit:
                found.append({**s, "clashes_with": hit["activity_name"]})
    return found


def replan_week(db_path: Optional[os.PathLike] = None, now: Optional[datetime] = None) -> Dict:
    """
    Proposes a new plan for the rest of this week. Missed sessions are marked skipped and
    their work is redistributed. Sessions the student moved by hand keep their slot.
    The accepted plan stays active until the student activates the proposal.
    """
    now = now or now_local()
    old = get_plan_covering(now.date().isoformat(), db_path=db_path)
    missed = get_missed_sessions(db_path=db_path, now=now)
    if missed:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with get_db(db_path) as conn:
            conn.executemany("UPDATE study_sessions SET status = 'skipped', updated_at = ? WHERE id = ?;",
                             [(stamp, s["id"]) for s in missed])
    upcoming = [s for s in (old or {}).get("sessions", []) if s["status"] == "scheduled" and not _is_past(s, now)]
    result = generate_weekly_plan("this week", db_path=db_path, now=now, keep_active_plan=True,
                                  fixed_sessions=[s for s in upcoming if s["is_manual"]])

    def slot(s: Dict) -> Tuple:
        return (s["task_id"], s["date"], s["start_time"], s["end_time"])
    before, after = {slot(s) for s in upcoming}, {slot(s) for s in result["sessions"]}
    result["missed"] = missed
    result["added"] = [s for s in result["sessions"] if slot(s) not in before]
    result["removed"] = [s for s in upcoming if slot(s) not in after]
    result["message"] = (
        f"Proposed plan #{result['plan_id']}: {len(missed)} missed session(s), "
        f"{len(result['added'])} new slot(s), {len(result['removed'])} slot(s) dropped. "
        "It is a draft until the student activates it."
    )
    return result


def _next_study_time(now: datetime, habits: Dict, study_hours_today: List[Interval]) -> datetime:
    """When the student's study hours next begin."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for offset in range(8):
        day = midnight + timedelta(days=offset)
        for start, _ in sorted(_open_hours(day.date(), habits, study_hours_today if offset == 0 else [])):
            begins = day.replace(hour=start // 60, minute=start % 60)
            if begins > now:
                return begins
    return now


def what_now(db_path: Optional[os.PathLike] = None, now: Optional[datetime] = None) -> Dict:
    """The single most useful thing to do right now, and why."""
    now = now or now_local()
    today, minute = now.date().isoformat(), now.hour * 60 + now.minute
    time_use = _time_use(today, today, db_path)
    blocked = _merge_intervals(_get_blocked_for_date(today, time_use["recurring"], time_use["commitments"]))
    for begin, end in blocked:
        if begin <= minute < end:
            events = get_daily_availability(today, db_path=db_path)["events"]
            current = [e["title"] for e in events if e["category"] != "study" and _hhmm_to_min(e["start_time"]) <= minute < _hhmm_to_min(e["end_time"])]
            return {"action": "busy", "until": _min_to_hhmm(end),
                    "reason": f"{' and '.join(current) or 'Something in your calendar'}. Next free at {_min_to_hhmm(end)}."}

    plan = get_plan_covering(today, db_path=db_path)
    for s in (plan or {}).get("sessions", []):
        if s["date"] == today and s["status"] == "scheduled" and \
                _hhmm_to_min(s["start_time"]) <= minute < _hhmm_to_min(s["end_time"]):
            return {"action": "session", "session_id": s["id"], "task_id": s["task_id"],
                    "title": s.get("task_title") or "Study session", "until": s["end_time"],
                    "minutes": _hhmm_to_min(s["end_time"]) - minute,
                    "reason": f"This is your planned session until {s['end_time']}."}

    tasks, remaining = _open_tasks_and_remaining(db_path)
    tasks = [t for t in tasks if remaining[t["id"]] > 0]
    if not tasks:
        if not list_tasks(status="all", limit=1, db_path=db_path):
            return {"action": "free", "title": "What do you need to get done?",
                    "reason": "Add your first task, and RAMS will find time for it."}
        return {"action": "free", "reason": "You have no unfinished work with time left on it."}
    task = min(tasks, key=lambda t: _task_urgency_key(t, now, True))
    moment = due_moment(task.get("due_at"), now.tzinfo)
    habits = get_habits(db_path)
    study_hours = _merge_intervals(_get_blocked_for_date(today, *time_use["study_time"]))
    closes = next((e for s, e in _open_hours(now.date(), habits, study_hours) if s <= minute < e), None)
    if closes is None:
        opens = _next_study_time(now, habits, study_hours)
        if not (moment and now < moment <= opens):  # due before then, so study hours can't wait
            when = "" if opens.date() == now.date() else " tomorrow" if (opens.date() - now.date()).days == 1 else f" on {opens:%A}"
            return {"action": "rest", "until": opens.strftime("%H:%M"),
                    "reason": f"This is outside your study hours. They start again{when} at {opens:%H:%M}, and '{task['title']}' comes first."}
        closes = min(DAY_MINUTES, minute + int((moment - now).total_seconds() // 60))
    next_block = min([b for b, _ in blocked if b > minute] + [closes])
    room = next_block - minute
    if room < 10:
        return {"action": "rest", "until": _min_to_hhmm(max(next_block, minute)),
                "reason": "There is not enough free time left to start something useful."}
    length = min(remaining[task["id"]], habits["session_minutes"], room)
    due, _ = due_day_and_cutoff(task.get("due_at"), now.tzinfo)
    if due is None:
        why = f"No deadlines are pressing, and this is {task['priority']} priority"
    elif moment <= now:
        why = f"It was due {due:%A} {due.day} {due:%B} and is overdue"
    else:
        why = f"It has your nearest deadline, {due:%A} {due.day} {due:%B}"
    return {"action": "task", "task_id": task["id"], "title": task["title"], "minutes": length,
            "reason": f"{why}. You are free for {room} minutes and it needs {remaining[task['id']]} more."}


def upcoming_free_minutes(days: int = 7, db_path: Optional[os.PathLike] = None, now: Optional[datetime] = None) -> Optional[int]:
    """Study time available over the next `days`, or None when no routine has been entered."""
    if not list_recurring_schedules(db_path=db_path):
        return None
    now = now or now_local()
    end = now.date() + timedelta(days=days - 1)
    return _allocate([], {}, now.date(), days, now, **_time_use(now.date().isoformat(), end.isoformat(), db_path),
                     **_habit_options(db_path))[1]


def simulate_extra_work(extra_tasks: List[Dict], end: date, db_path: Optional[os.PathLike] = None,
                        now: Optional[datetime] = None) -> Dict:
    """What would slip if `extra_tasks` were added? Compares both schedules without saving anything."""
    now = now or now_local()
    start = now.date()
    days = max(1, (end - start).days + 1)
    tasks, remaining = _open_tasks_and_remaining(db_path)
    options = dict(
        **_habit_options(db_path),
        **_time_use(start.isoformat(), end.isoformat(), db_path),
        used_today=_completed_minutes_on(start.isoformat(), db_path),
    )
    extras = [{**t, "id": -(i + 1), "status": "pending"} for i, t in enumerate(extra_tasks)]
    _, available, before = _best_allocation(tasks, remaining, start, days, now, **options)
    combined = {**remaining, **{t["id"]: t["estimated_minutes"] for t in extras}}
    sessions, _, after = _best_allocation(tasks + extras, combined, start, days, now, **options)

    def due_inside(task: Dict) -> bool:
        due, _ = due_day_and_cutoff(task.get("due_at"), now.tzinfo)
        return due is not None and due <= end
    extra_minutes = sum(t["estimated_minutes"] for t in extras)
    existing = sum(remaining[t["id"]] - before[t["id"]] for t in tasks)
    return {
        "available_minutes": available,
        "existing_minutes": existing,
        "extra_minutes": extra_minutes,
        "free_minutes": available - existing,
        "slipping": [{"task_id": t["id"], "title": t["title"], "due_at": t["due_at"],
                      "minutes_short": after[t["id"]]}
                     for t in tasks if due_inside(t) and after[t["id"]] > before[t["id"]]],
        "already_short": [{"task_id": t["id"], "title": t["title"], "minutes_short": before[t["id"]]}
                          for t in tasks if due_inside(t) and before[t["id"]] > 0],
        "extra_unplaced_minutes": sum(after[t["id"]] for t in extras),
        "has_routine": bool(options["recurring"] or options["study_time"][0]),
        "sessions": [s for s in sessions if s["task_id"] < 0],
    }


# ---------------------------------------------------------------------------
# Additional query helpers
# ---------------------------------------------------------------------------

def get_daily_plan_sessions(
    target_date: str,
    plan_id: Optional[int] = None,
    db_path: Optional[os.PathLike] = None,
) -> List[Dict]:
    from rams.services.availability import parse_and_validate_date
    norm_date = parse_and_validate_date(target_date)
    if plan_id is None:
        plan = get_plan_covering(norm_date, db_path=db_path)
        if not plan:
            return []
        plan_id = plan["id"]
    with get_db(db_path) as conn:
        rows = conn.execute(
            "SELECT ss.*, t.title as task_title, t.priority, t.due_at "
            "FROM study_sessions ss "
            "LEFT JOIN tasks t ON ss.task_id = t.id "
            "WHERE ss.plan_id = ? AND ss.date = ? "
            "ORDER BY ss.start_time;",
            (plan_id, norm_date),
        ).fetchall()
        return [dict(r) for r in rows]


def get_unscheduled_tasks(
    plan_id: Optional[int] = None,
    db_path: Optional[os.PathLike] = None,
) -> List[Dict]:
    plan = get_plan(plan_id, db_path=db_path) if plan_id else get_active_plan(db_path=db_path)
    if not plan:
        return list_tasks(status="pending", limit=100, db_path=db_path)
    scheduled_task_ids = {s["task_id"] for s in plan.get("sessions", []) if s.get("task_id")}
    all_pending = list_tasks(status="all", limit=200, db_path=db_path)
    return [
        t for t in all_pending
        if t["status"] in ("pending", "in_progress") and t["id"] not in scheduled_task_ids
    ]


def get_plan_summary_text(plan: Dict) -> str:
    s = plan.get("summary") or plan
    lines = [
        f"**Weekly Study Plan -- {s.get('week_start', '?')} to {s.get('week_end', '?')}**",
        f"- Plan ID: #{s.get('plan_id', plan.get('id', '?'))}",
        f"- Status: `{plan.get('status', 'draft')}`",
        f"- Available study time: {s.get('total_available_hours', round(plan.get('total_available_minutes', 0) / 60, 1))} hrs",
        f"- Scheduled study time: {s.get('total_scheduled_hours', round(plan.get('total_scheduled_minutes', 0) / 60, 1))} hrs",
        f"- Study sessions: {s.get('sessions_count', len(plan.get('sessions', [])))}",
        f"- Tasks covered: {s.get('tasks_scheduled_count', '?')}",
    ]
    if plan.get("manually_edited"):
        lines.append("- This plan has been manually edited.")
    unsch = s.get("tasks_not_scheduled") or plan.get("unscheduled_task_ids") or []
    if unsch:
        lines.append(f"- {len(unsch)} task(s) could not be scheduled: IDs {unsch}")
    warn = s.get("overload_warning") or plan.get("overload_warning")
    if warn:
        lines.append(f"\nOverload warning: {warn}")
    return "\n".join(lines)
