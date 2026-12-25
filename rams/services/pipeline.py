"""Opportunity pipeline: does it fit, what would slip, and turning a yes into scheduled work."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from rams.db import get_db
from rams.services import internships
from rams.services.planning import simulate_extra_work
from rams.services.tasks import create_task
from rams.timeutil import now_local

STAGES = ("discovered", "interested", "evaluating", "registered", "in_progress", "submitted", "skipped")
DEFAULT_HOURS = 20.0
APPLY_HOURS = 3.0  # an internship application: adapting the CV, a short note, the form
# Internships use the same stored stages under names that suit an application.
INTERNSHIP_STAGES = {"interested": "interested", "registered": "applied", "in_progress": "interview", "submitted": "offer", "skipped": "closed"}
MAX_HORIZON_DAYS = 60
# Above this share of free time, a plan has no slack for things going wrong.
TIGHT_THRESHOLD = 0.8


def _opportunity(opportunity_id: int, db_path=None) -> Dict[str, Any]:
    with get_db(db_path) as conn:
        row = conn.execute("SELECT * FROM opportunities WHERE id = ?;", (opportunity_id,)).fetchone()
    if not row:
        raise ValueError(f"Opportunity #{opportunity_id} not found.")
    return dict(row)


def _day(value: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def default_hours(opp: Dict[str, Any]) -> float:
    return APPLY_HOURS if opp["opportunity_type"] == internships.KIND else DEFAULT_HOURS


def get_pipeline(db_path=None) -> List[Dict[str, Any]]:
    with get_db(db_path) as conn:
        rows = conn.execute(
            """SELECT p.*, o.title, o.platform, o.organizer, o.opportunity_type, o.registration_deadline, o.submission_deadline, o.event_end_date,
                      COUNT(t.id) AS task_count, COALESCE(SUM(t.status = 'completed'), 0) AS tasks_done
               FROM opportunity_pipeline p JOIN opportunities o ON o.id = p.opportunity_id
               LEFT JOIN opportunity_tasks ot ON ot.opportunity_id = p.opportunity_id
               LEFT JOIN tasks t ON t.id = ot.task_id
               GROUP BY p.opportunity_id ORDER BY p.updated_at DESC;""").fetchall()
        return [dict(r) for r in rows]


def set_stage(opportunity_id: int, stage: str, estimated_hours: Optional[float] = None, db_path=None) -> Dict[str, Any]:
    stage = stage.strip().lower().replace(" ", "_")
    opp = _opportunity(opportunity_id, db_path)
    names = INTERNSHIP_STAGES if opp["opportunity_type"] == internships.KIND else {}
    stage = {name: stored for stored, name in names.items()}.get(stage, stage)
    if stage not in STAGES:
        raise ValueError(f"Stage must be one of: {', '.join(names.values() or STAGES)}.")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_db(db_path) as conn:
        conn.execute(
            """INSERT INTO opportunity_pipeline (opportunity_id, stage, estimated_hours, updated_at) VALUES (?, ?, ?, ?)
               ON CONFLICT (opportunity_id) DO UPDATE SET stage = excluded.stage, updated_at = excluded.updated_at,
               estimated_hours = COALESCE(excluded.estimated_hours, estimated_hours);""",
            (opportunity_id, stage, estimated_hours, now))
        open_tasks = conn.execute(
            "SELECT COUNT(*) FROM opportunity_tasks ot JOIN tasks t ON t.id = ot.task_id "
            "WHERE ot.opportunity_id = ? AND t.status != 'completed';", (opportunity_id,)).fetchone()[0]
    message = f"'{opp['title']}' is now {names.get(stage, stage).replace('_', ' ')}."
    if stage == "skipped" and open_tasks:
        message += f" It still has {open_tasks} open task(s); delete them if you no longer need them."
    return {"success": True, "opportunity_id": opportunity_id, "stage": stage, "open_tasks": open_tasks, "message": message}


def propose_tasks(opportunity_id: int, hours: Optional[float] = None, already_registered: bool = False,
                  now: Optional[datetime] = None, db_path=None) -> Dict[str, Any]:
    """The tasks entering would create. Raises ValueError when dates make that impossible."""
    opp = _opportunity(opportunity_id, db_path)
    hours = default_hours(opp) if hours is None else float(hours)
    if not 1 <= hours <= 300:
        raise ValueError("Estimated hours must be between 1 and 300.")
    today = (now or now_local()).date()
    if opp["opportunity_type"] == internships.KIND:
        return _application_tasks(opp, hours, already_registered, today)
    register_by = _day(opp["registration_deadline"]) or _day(opp["application_deadline"])
    finish_by = _day(opp["submission_deadline"]) or _day(opp["event_end_date"]) or _day(opp["event_start_date"])
    if not finish_by:
        raise ValueError("No submission or event date is known. Check the source page before planning around it.")
    if finish_by < today:
        raise ValueError(f"This opportunity ended on {finish_by}.")
    if (finish_by - today).days > MAX_HORIZON_DAYS:
        raise ValueError(f"It finishes on {finish_by}, more than {MAX_HORIZON_DAYS} days away. Check again closer to the date.")
    if not already_registered and register_by and register_by < today:
        raise ValueError(f"Registration closed on {register_by}. Mark it as already registered if you signed up.")

    span = (finish_by - today).days
    minutes = int(hours * 60)
    idea, demo = int(minutes * 0.15), int(minutes * 0.2)
    title = opp["title"]
    tasks = [] if already_registered else [
        {"title": f"{title}: register", "estimated_minutes": 30, "due_at": min(register_by or finish_by, finish_by).isoformat()}]
    tasks += [
        {"title": f"{title}: idea and plan", "estimated_minutes": idea, "due_at": (today + timedelta(days=span * 3 // 10)).isoformat()},
        {"title": f"{title}: build", "estimated_minutes": minutes - idea - demo, "due_at": (today + timedelta(days=span * 17 // 20)).isoformat()},
        {"title": f"{title}: demo and submit", "estimated_minutes": demo, "due_at": finish_by.isoformat()},
    ]
    return {"opportunity": opp, "hours": hours, "finish_by": finish_by,
            "tasks": [{**t, "priority": "high"} for t in tasks]}


def _application_tasks(opp: Dict[str, Any], hours: float, applied: bool, today: date) -> Dict[str, Any]:
    closes = _day(opp["registration_deadline"]) or _day(opp["application_deadline"])
    if applied:
        return {"opportunity": opp, "hours": hours, "finish_by": max(closes or today, today), "tasks": []}
    if not closes:
        raise ValueError("No application deadline is known. Check the source page before planning around it.")
    if closes < today:
        raise ValueError(f"Applications closed on {closes}.")
    # Employers often choose as applications arrive, so aim for this week even when the deadline is later.
    finish = min(closes, today + timedelta(days=6))
    name = f"{opp['title']}{' at ' + opp['organizer'] if opp['organizer'] else ''}"
    minutes = int(hours * 60)
    apply = min(30, minutes // 2)
    return {"opportunity": opp, "hours": hours, "finish_by": finish, "tasks": [
        {"title": f"{name}: adapt CV and write a note", "estimated_minutes": minutes - apply, "due_at": max(today, finish - timedelta(days=1)).isoformat(), "priority": "high"},
        {"title": f"{name}: apply", "estimated_minutes": apply, "due_at": finish.isoformat(), "priority": "high"},
    ]}


def check_capacity(opportunity_id: int, hours: Optional[float] = None, already_registered: bool = False,
                   now: Optional[datetime] = None, db_path=None, weekly_hours: Optional[float] = None) -> Dict[str, Any]:
    """Would this fit around existing work? Deterministic; saves nothing. For an internship, hours is
    the time to apply and weekly_hours the time it takes once it starts."""
    now = now or now_local()
    opp = _opportunity(opportunity_id, db_path)
    if _linked_task_ids(opportunity_id, db_path):
        return {"success": False, "verdict": "already_planned", "title": opp["title"],
                "message": "This opportunity's tasks are already in your task list."}
    try:
        proposal = propose_tasks(opportunity_id, hours, already_registered, now, db_path)
    except ValueError as exc:
        return {"success": False, "verdict": "unknown", "title": opp["title"], "message": str(exc)}
    sim = simulate_extra_work(proposal["tasks"], proposal["finish_by"], db_path, now)
    free = sim["free_minutes"]
    if sim["slipping"] or sim["extra_unplaced_minutes"]:
        verdict = "does_not_fit"
        parts = [f"'{t['title']}' would be {t['minutes_short']} minutes short" for t in sim["slipping"]]
        if sim["extra_unplaced_minutes"]:
            parts.append(f"{round(sim['extra_unplaced_minutes'] / 60, 1)}h of the new work has no slot")
        message = "It does not fit: " + "; ".join(parts) + "."
    elif free <= 0 or sim["extra_minutes"] / free > TIGHT_THRESHOLD:
        verdict, message = "tight", "It fits, but leaves little slack if anything runs over."
    else:
        verdict, message = "fits", "It fits around your current work."
    warnings = []
    if hours is None:
        what = "to apply" if opp["opportunity_type"] == internships.KIND else "of work"
        warnings.append(f"Assumes {default_hours(opp):g} hours {what}. Change this to your own estimate.")
    if not sim["has_routine"]:
        warnings.append("You have not added classes or other routines, so your free time is overstated.")
    if sim["already_short"]:
        warnings.append(f"{len(sim['already_short'])} existing task(s) already do not fit before their deadlines.")
    weekly = None
    if opp["opportunity_type"] == internships.KIND:
        weekly = internships.weekly_fit(opp, weekly_hours, db_path=db_path)
        message = weekly["message"] + ("" if verdict == "fits" else " Applying now is also hard: " + message[0].lower() + message[1:])
        order = ["fits", "unknown", "tight", "does_not_fit"]
        verdict = max(verdict, weekly["verdict"], key=order.index)
        if weekly["assumed"]:
            warnings.append(f"The listing states no weekly hours, so this assumes {weekly['weekly_hours']:g}.")
        if opp["fee_warning"]:
            warnings.insert(0, f"It seems to ask you to pay: \"{opp['fee_warning']}\" Real internships rarely do.")
    return {"success": True, "verdict": verdict, "message": message, "title": opp["title"], "weekly": weekly,
            "assumed_hours": proposal["hours"], "finish_by": proposal["finish_by"].isoformat(),
            "free_hours": round(free / 60, 1), "slipping": sim["slipping"], "already_short": sim["already_short"],
            "unplaced_hours": round(sim["extra_unplaced_minutes"] / 60, 1),
            "proposed_tasks": proposal["tasks"], "warnings": warnings}


def _linked_task_ids(opportunity_id: int, db_path=None) -> List[int]:
    with get_db(db_path) as conn:
        return [r[0] for r in conn.execute("SELECT task_id FROM opportunity_tasks WHERE opportunity_id = ?;", (opportunity_id,))]


def pursue(opportunity_id: int, hours: Optional[float] = None, already_registered: bool = False,
           confirmed: bool = False, now: Optional[datetime] = None, db_path=None) -> Dict[str, Any]:
    """Adds the opportunity's tasks. Safe to repeat: tasks are only ever created once."""
    if _linked_task_ids(opportunity_id, db_path):
        return {"success": False, "message": "This opportunity's tasks are already in your task list."}
    proposal = propose_tasks(opportunity_id, hours, already_registered, now, db_path)
    title = proposal["opportunity"]["title"]
    applying = proposal["opportunity"]["opportunity_type"] == internships.KIND
    if not confirmed:
        return {"success": False, "confirmation_required": True,
                "message": f"Add {len(proposal['tasks'])} tasks ({proposal['hours']:g} hours) for '{title}', due by {proposal['finish_by']}?"}
    ids = [create_task(**t, db_path=db_path)["id"] for t in proposal["tasks"]]
    with get_db(db_path) as conn:
        conn.executemany("INSERT OR IGNORE INTO opportunity_tasks (opportunity_id, task_id) VALUES (?, ?);",
                         [(opportunity_id, i) for i in ids])
    set_stage(opportunity_id, "registered" if already_registered else "interested", proposal["hours"], db_path)
    return {"success": True, "task_ids": ids,
            "message": f"Now tracking '{title}'." if applying and not ids else f"Added {len(ids)} tasks for '{title}'. Replan your week to schedule them."}
