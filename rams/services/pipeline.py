"""Opportunity pipeline: does it fit, what would slip, and turning a yes into scheduled work."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from rams.db import get_db
from rams.services.planning import simulate_extra_work
from rams.services.tasks import create_task
from rams.timeutil import now_local

STAGES = ("discovered", "interested", "evaluating", "registered", "in_progress", "submitted", "skipped")
DEFAULT_HOURS = 20.0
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


def get_pipeline(db_path=None) -> List[Dict[str, Any]]:
    with get_db(db_path) as conn:
        rows = conn.execute(
            """SELECT p.*, o.title, o.platform, o.registration_deadline, o.submission_deadline, o.event_end_date,
                      COUNT(t.id) AS task_count, COALESCE(SUM(t.status = 'completed'), 0) AS tasks_done
               FROM opportunity_pipeline p JOIN opportunities o ON o.id = p.opportunity_id
               LEFT JOIN opportunity_tasks ot ON ot.opportunity_id = p.opportunity_id
               LEFT JOIN tasks t ON t.id = ot.task_id
               GROUP BY p.opportunity_id ORDER BY p.updated_at DESC;""").fetchall()
        return [dict(r) for r in rows]


def set_stage(opportunity_id: int, stage: str, estimated_hours: Optional[float] = None, db_path=None) -> Dict[str, Any]:
    stage = stage.strip().lower().replace(" ", "_")
    if stage not in STAGES:
        raise ValueError(f"Stage must be one of: {', '.join(STAGES)}.")
    opp = _opportunity(opportunity_id, db_path)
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
    message = f"'{opp['title']}' is now {stage.replace('_', ' ')}."
    if stage == "skipped" and open_tasks:
        message += f" It still has {open_tasks} open task(s); delete them if you no longer need them."
    return {"success": True, "opportunity_id": opportunity_id, "stage": stage, "open_tasks": open_tasks, "message": message}


def propose_tasks(opportunity_id: int, hours: Optional[float] = None, already_registered: bool = False,
                  now: Optional[datetime] = None, db_path=None) -> Dict[str, Any]:
    """The tasks entering would create. Raises ValueError when dates make that impossible."""
    hours = DEFAULT_HOURS if hours is None else float(hours)
    if not 1 <= hours <= 300:
        raise ValueError("Estimated hours must be between 1 and 300.")
    opp = _opportunity(opportunity_id, db_path)
    today = (now or now_local()).date()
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


def check_capacity(opportunity_id: int, hours: Optional[float] = None, already_registered: bool = False,
                   now: Optional[datetime] = None, db_path=None) -> Dict[str, Any]:
    """Would this fit around existing work? Deterministic; saves nothing."""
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
            parts.append(f"{round(sim['extra_unplaced_minutes'] / 60, 1)}h of the hackathon work has no slot")
        message = "It does not fit: " + "; ".join(parts) + "."
    elif free <= 0 or sim["extra_minutes"] / free > TIGHT_THRESHOLD:
        verdict, message = "tight", "It fits, but leaves little slack if anything runs over."
    else:
        verdict, message = "fits", "It fits around your current work."
    warnings = []
    if hours is None:
        warnings.append(f"Assumes {DEFAULT_HOURS:g} hours of work. Change this to your own estimate.")
    if not sim["has_routine"]:
        warnings.append("You have not added classes or other routines, so your free time is overstated.")
    if sim["already_short"]:
        warnings.append(f"{len(sim['already_short'])} existing task(s) already do not fit before their deadlines.")
    return {"success": True, "verdict": verdict, "message": message, "title": opp["title"],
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
    if not confirmed:
        return {"success": False, "confirmation_required": True,
                "message": f"Add {len(proposal['tasks'])} tasks ({proposal['hours']:g} hours) for '{title}', due by {proposal['finish_by']}?"}
    ids = [create_task(**t, db_path=db_path)["id"] for t in proposal["tasks"]]
    with get_db(db_path) as conn:
        conn.executemany("INSERT OR IGNORE INTO opportunity_tasks (opportunity_id, task_id) VALUES (?, ?);",
                         [(opportunity_id, i) for i in ids])
    set_stage(opportunity_id, "registered" if already_registered else "interested", proposal["hours"], db_path)
    return {"success": True, "task_ids": ids,
            "message": f"Added {len(ids)} tasks for '{title}'. Replan your week to schedule them."}
