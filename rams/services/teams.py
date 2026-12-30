"""Team scheduling: members, weekly availability, shared windows, ownership and workload."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from rams import accounts
from rams.services.availability import (
    ORDERED_WEEKDAYS, list_recurring_schedules, normalize_days_of_week,
    parse_and_validate_date, parse_and_validate_time,
)
from rams.db import get_db
from rams.services.planning import (
    DAY_END_HOUR, DAY_START_HOUR, _free_windows, _hhmm_to_min, _merge_intervals, _min_to_hhmm,
)
from rams.timeutil import today_local


def _required(value: Optional[str], label: str) -> str:
    if not value or not value.strip():
        raise ValueError(f"{label} is required.")
    return value.strip()


def _row(table: str, row_id: int, label: str, db_path=None) -> Dict[str, Any]:
    with get_db(db_path) as conn:
        row = conn.execute(f"SELECT * FROM {table} WHERE id = ?;", (row_id,)).fetchone()
    if not row:
        raise ValueError(f"{label} #{row_id} not found.")
    return dict(row)


# ── Teams and members ────────────────────────────────────────────────────────

def create_team(name: str, db_path=None) -> Dict[str, Any]:
    name = _required(name, "Team name")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_db(db_path) as conn:
        if conn.execute("SELECT 1 FROM teams WHERE LOWER(name) = LOWER(?);", (name,)).fetchone():
            raise ValueError(f"A team named '{name}' already exists.")
        team_id = conn.execute("INSERT INTO teams (name, created_at) VALUES (?, ?);", (name, now)).lastrowid
    return {"id": team_id, "name": name}


def list_teams(db_path=None) -> List[Dict[str, Any]]:
    with get_db(db_path) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM teams ORDER BY name;")]


def delete_team(team_id: int, db_path=None) -> None:
    _row("teams", team_id, "Team", db_path)
    with get_db(db_path) as conn:
        conn.execute("DELETE FROM teams WHERE id = ?;", (team_id,))


def add_member(team_id: int, name: str, role: Optional[str] = None, skills: Optional[str] = None,
               weekly_hours: float = 10, is_self: bool = False, db_path=None) -> Dict[str, Any]:
    _row("teams", team_id, "Team", db_path)
    name = _required(name, "Member name")
    if weekly_hours < 0:
        raise ValueError("Weekly hours cannot be negative.")
    with get_db(db_path) as conn:
        if conn.execute("SELECT 1 FROM team_members WHERE team_id = ? AND LOWER(name) = LOWER(?);", (team_id, name)).fetchone():
            raise ValueError(f"'{name}' is already in this team.")
        if is_self and conn.execute("SELECT 1 FROM team_members WHERE team_id = ? AND is_self = 1;", (team_id,)).fetchone():
            raise ValueError("You are already in this team.")
        member_id = conn.execute(
            "INSERT INTO team_members (team_id, name, role, skills, weekly_hours, is_self) VALUES (?, ?, ?, ?, ?, ?);",
            (team_id, name, role or None, skills or None, weekly_hours, int(is_self))).lastrowid
    return _row("team_members", member_id, "Member", db_path)


def remove_member(member_id: int, db_path=None) -> None:
    """Their tasks stay and become unowned."""
    if _row("team_members", member_id, "Member", db_path)["account"]:
        raise ValueError("They joined with their own account, so only whoever started the team can remove them.")
    with get_db(db_path) as conn:
        conn.execute("DELETE FROM team_members WHERE id = ?;", (member_id,))


def list_members(team_id: int, db_path=None) -> List[Dict[str, Any]]:
    """Members with weekly free windows. The student's own come from their RAMS routine.
    In a shared team everyone who joined keeps their own up to date; see shared_teams.py."""
    with get_db(db_path) as conn:
        members = [dict(r) for r in conn.execute("SELECT * FROM team_members WHERE team_id = ? ORDER BY id;", (team_id,))]
        rows = [dict(r) for r in conn.execute(
            "SELECT a.* FROM team_availability a JOIN team_members m ON m.id = a.member_id WHERE m.team_id = ?;", (team_id,))]
    for m in members:
        account = m.pop("account")
        m["joined"] = account is not None
        if m["is_self"]:
            m["free"] = own_free_time(db_path)
            continue
        m["is_self"] = int(m["joined"] and account == accounts.current())
        by_day = {day: _merge_intervals([(_hhmm_to_min(r["start_time"]), _hhmm_to_min(r["end_time"]))
                                         for r in rows if r["member_id"] == m["id"] and r["day_of_week"] == day]) for day in ORDERED_WEEKDAYS}
        m["free"] = {day: windows for day, windows in by_day.items() if windows}
    return members


def own_free_time(db_path=None) -> Dict[str, List[tuple]]:
    """The student's free windows by weekday, from their routine. Empty when they have not entered one."""
    routine = list_recurring_schedules(db_path=db_path)
    free = {}
    for day in ORDERED_WEEKDAYS if routine else []:
        blocked = [(_hhmm_to_min(r["start_time"]), _hhmm_to_min(r["end_time"])) for r in routine
                   if day in [d.strip() for d in r["days_of_week"].split(",")]]
        windows = _free_windows(blocked, DAY_START_HOUR * 60, DAY_END_HOUR * 60, 15)
        if windows:
            free[day] = windows
    return free


def add_availability(member_id: int, days: str, start_time: str, end_time: str, db_path=None) -> None:
    member = _row("team_members", member_id, "Member", db_path)
    if member["is_self"] or member["account"]:
        raise ValueError("Free time comes from the routine of each person who uses RAMS. You can change your own under Routine.")
    start, end = parse_and_validate_time(start_time), parse_and_validate_time(end_time)
    if start >= end:
        raise ValueError("Start time must be before end time. Split overnight availability into two entries.")
    with get_db(db_path) as conn:
        for day in normalize_days_of_week(days):
            conn.execute("INSERT INTO team_availability (member_id, day_of_week, start_time, end_time) VALUES (?, ?, ?, ?);",
                         (member_id, day, start, end))


def clear_availability(member_id: int, db_path=None) -> None:
    if _row("team_members", member_id, "Member", db_path)["account"]:
        raise ValueError("Only they can change their free time.")
    with get_db(db_path) as conn:
        conn.execute("DELETE FROM team_availability WHERE member_id = ?;", (member_id,))


def shared_windows(team_id: int, min_minutes: int = 60, min_members: Optional[int] = None, db_path=None) -> Dict[str, Any]:
    """Weekly windows when enough members are free. Unknown availability is reported, never assumed."""
    _row("teams", team_id, "Team", db_path)
    members = list_members(team_id, db_path)
    known = [m for m in members if m["free"]]
    need = min_members or max(2, len(members))
    windows = []
    for day in ORDERED_WEEKDAYS:
        edges = sorted({t for m in known for w in m["free"].get(day, []) for t in w})
        segments = [(a, b, frozenset(m["id"] for m in known if any(s <= a and b <= e for s, e in m["free"].get(day, []))))
                    for a, b in zip(edges, edges[1:])]
        found = {}
        for group in {g for _, _, g in segments if len(g) >= need}:
            for begin, end in _merge_intervals([(a, b) for a, b, g in segments if group <= g]):
                if end - begin >= min_minutes:
                    found[(begin, end)] = max(found.get((begin, end), group), group, key=len)
        for (begin, end), group in sorted(found.items()):
            windows.append({"day": day, "start_time": _min_to_hhmm(begin), "end_time": _min_to_hhmm(end),
                            "minutes": end - begin, "members": [m["name"] for m in known if m["id"] in group]})
    windows.sort(key=lambda w: (-len(w["members"]), -w["minutes"]))
    return {"windows": windows, "members_needed": need,
            "missing_availability": [m["name"] for m in members if not m["free"]]}


# ── Tasks ────────────────────────────────────────────────────────────────────

def add_task(team_id: int, title: str, estimated_minutes: int = 60, due_date: Optional[str] = None,
             owner_id: Optional[int] = None, depends_on_id: Optional[int] = None, db_path=None) -> Dict[str, Any]:
    _row("teams", team_id, "Team", db_path)
    title = _required(title, "Task title")
    if int(estimated_minutes) <= 0:
        raise ValueError("Estimated minutes must be positive.")
    due = parse_and_validate_date(due_date) if due_date else None
    _check_links(team_id, owner_id, depends_on_id, db_path)
    with get_db(db_path) as conn:
        task_id = conn.execute(
            "INSERT INTO team_tasks (team_id, title, owner_id, estimated_minutes, due_date, depends_on_id) VALUES (?, ?, ?, ?, ?, ?);",
            (team_id, title, owner_id, int(estimated_minutes), due, depends_on_id)).lastrowid
    return _row("team_tasks", task_id, "Team task", db_path)


def _check_links(team_id: int, owner_id: Optional[int], depends_on_id: Optional[int], db_path=None) -> None:
    if owner_id is not None and _row("team_members", owner_id, "Member", db_path)["team_id"] != team_id:
        raise ValueError("The owner must be a member of this team.")
    if depends_on_id is not None and _row("team_tasks", depends_on_id, "Team task", db_path)["team_id"] != team_id:
        raise ValueError("A task can only depend on another task in the same team.")


def update_task(task_id: int, db_path=None, **changes) -> Dict[str, Any]:
    """Accepts status, owner_id (None to unassign)."""
    task = _row("team_tasks", task_id, "Team task", db_path)
    unknown = set(changes) - {"status", "owner_id"}
    if unknown:
        raise ValueError(f"Cannot update: {', '.join(sorted(unknown))}.")
    if changes.get("status") not in (None, "pending", "in_progress", "completed"):
        raise ValueError("Status must be pending, in_progress or completed.")
    _check_links(task["team_id"], changes.get("owner_id"), None, db_path)
    with get_db(db_path) as conn:
        for column, value in changes.items():
            conn.execute(f"UPDATE team_tasks SET {column} = ? WHERE id = ?;", (value, task_id))
    return _row("team_tasks", task_id, "Team task", db_path)


def delete_task(task_id: int, db_path=None) -> None:
    with get_db(db_path) as conn:
        conn.execute("DELETE FROM team_tasks WHERE id = ?;", (task_id,))


def list_tasks(team_id: int, db_path=None) -> List[Dict[str, Any]]:
    with get_db(db_path) as conn:
        return [dict(r) for r in conn.execute(
            """SELECT t.*, m.name AS owner, d.title AS depends_on, d.status AS depends_on_status, d.due_date AS depends_on_due
               FROM team_tasks t LEFT JOIN team_members m ON m.id = t.owner_id LEFT JOIN team_tasks d ON d.id = t.depends_on_id
               WHERE t.team_id = ? ORDER BY t.status = 'completed', t.due_date IS NULL, t.due_date, t.id;""", (team_id,))]


def _week_load(tasks: List[Dict[str, Any]], member_id: int) -> int:
    """Minutes due within seven days, plus overdue and undated work."""
    horizon = (today_local() + timedelta(days=7)).isoformat()
    return sum(t["estimated_minutes"] for t in tasks if t["owner_id"] == member_id
               and t["status"] != "completed" and (not t["due_date"] or t["due_date"] <= horizon))


def team_overview(team_id: int, db_path=None) -> Dict[str, Any]:
    team = _row("teams", team_id, "Team", db_path)
    del team["owner_account"]  # nothing teammates or the AI should see
    members, tasks = list_members(team_id, db_path), list_tasks(team_id, db_path)
    today = today_local().isoformat()
    issues = []
    for m in members:
        m["week_minutes"] = _week_load(tasks, m["id"])
        if m["week_minutes"] > m["weekly_hours"] * 60:
            issues.append(f"{m['name']} is overloaded: {m['week_minutes'] / 60:.1f}h of work for {m['weekly_hours']:g}h a week.")
        if not m["free"]:
            issues.append(f"{m['name']}'s availability is unknown.")
    for t in tasks:
        if t["status"] == "completed":
            continue
        if not t["owner_id"]:
            issues.append(f"'{t['title']}' has no owner.")
        if t["due_date"] and t["due_date"] < today:
            issues.append(f"'{t['title']}' is overdue (was due {t['due_date']}).")
        if t["depends_on"] and t["depends_on_status"] != "completed" and t["due_date"] and \
                t["depends_on_due"] and t["depends_on_due"] > t["due_date"]:
            issues.append(f"'{t['title']}' is due before '{t['depends_on']}', which it depends on.")
    return {"team": team, "members": members, "tasks": tasks, "issues": issues}


def suggest_owners(team_id: int, db_path=None) -> List[Dict[str, Any]]:
    """Proposes owners for unowned tasks: matching skills first, then the least-loaded member. Saves nothing."""
    members, tasks = list_members(team_id, db_path), list_tasks(team_id, db_path)
    load = {m["id"]: _week_load(tasks, m["id"]) for m in members}
    words = {m["id"]: set(re.findall(r"[a-z0-9+#]{2,}", f"{m['skills'] or ''} {m['role'] or ''}".lower())) for m in members}
    suggestions = []
    unowned = [t for t in tasks if not t["owner_id"] and t["status"] != "completed"]
    for t in sorted(unowned, key=lambda t: -t["estimated_minutes"]):
        fits = [m for m in members if load[m["id"]] + t["estimated_minutes"] <= m["weekly_hours"] * 60]
        if not fits:
            suggestions.append({"task_id": t["id"], "title": t["title"], "owner_id": None, "owner": None,
                                "reason": "Nobody has enough hours left this week."})
            continue
        title_words = set(re.findall(r"[a-z0-9+#]{2,}", t["title"].lower()))

        def rank(m: Dict[str, Any]):
            return (-len(title_words & words[m["id"]]), (load[m["id"]] + t["estimated_minutes"]) / (m["weekly_hours"] * 60))
        pick = min(fits, key=rank)
        shared = sorted(title_words & words[pick["id"]])
        load[pick["id"]] += t["estimated_minutes"]
        suggestions.append({"task_id": t["id"], "title": t["title"], "owner_id": pick["id"], "owner": pick["name"],
                            "reason": f"Matches {', '.join(shared)}" if shared else "Has the most spare time"})
    return suggestions
