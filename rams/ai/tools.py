"""
Tools module for RAMS.
Defines callable tools, tool execution handler, and error reporting.
"""

import ast
import math
import operator
import os
import datetime
from typing import Dict, Any, Callable, Optional, List
from rams.timeutil import today_local
from rams.services.memory import search_memories_for_context

_OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.USub: operator.neg, ast.UAdd: operator.pos,
}
_FUNCTIONS = {"abs": abs, "round": round, "min": min, "max": max, "sqrt": math.sqrt, "sin": math.sin,
              "cos": math.cos, "tan": math.tan, "log": math.log}
_CONSTANTS = {"pi": math.pi, "e": math.e}


def _power(base: float, exponent: float) -> float:
    if abs(exponent) > 1000 or abs(base) > 1e100:
        raise ValueError("That power is too large to calculate.")
    return base ** exponent


def _evaluate(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.Name) and node.id in _CONSTANTS:
        return _CONSTANTS[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPERATORS:
        return _OPERATORS[type(node.op)](_evaluate(node.operand))
    if isinstance(node, ast.BinOp):
        left, right = _evaluate(node.left), _evaluate(node.right)
        if isinstance(node.op, ast.Pow):
            return _power(left, right)
        if type(node.op) in _OPERATORS:
            return _OPERATORS[type(node.op)](left, right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        arguments = [_evaluate(a) for a in node.args]
        if node.func.id == "pow" and len(arguments) == 2:
            return _power(*arguments)
        if node.func.id in _FUNCTIONS:
            return _FUNCTIONS[node.func.id](*arguments)
    raise ValueError("Only numbers, + - * / // % **, and basic math functions are supported.")


def calculate(expression: str) -> str:
    """
    Evaluates arithmetic such as '25 * 4 + 10' or 'sqrt(144)'.

    Args:
        expression: The arithmetic to evaluate.
    """
    if len(expression) > 500:
        raise ValueError("That expression is too long.")
    try:
        tree = ast.parse(expression.strip().replace("^", "**"), mode="eval")
    except SyntaxError:
        raise ValueError(f"'{expression}' is not valid arithmetic.")
    return str(_evaluate(tree.body))


def get_current_time(timezone_str: str = "UTC") -> str:
    """Returns the student's current local date and time, plus the same instant in UTC."""
    from rams.timeutil import now_local
    local = now_local()
    now = local.astimezone(datetime.timezone.utc)
    return (
        f"Current local time: {local.strftime('%A %Y-%m-%d %H:%M:%S %Z')} | "
        f"Current UTC Time: {now.strftime('%Y-%m-%d %H:%M:%S UTC')}"
    )


def search_rams_memory(query: str) -> str:
    """
    Explicit tool to search RAMS's SQLite memory store for past facts and project information.
    """
    results = search_memories_for_context(query, limit=5)
    if not results:
        return f"No memories found matching query: '{query}'"
    lines = [f"- [{m['category']}] {m['key']}: {m['value']}" for m in results]
    return "\n".join(lines)


# ============================================================================
# Student Task Manager Tools
# ============================================================================

def create_student_task(
    title: str,
    description: Optional[str] = None,
    due_at: Optional[str] = None,
    priority: str = "medium",
    estimated_minutes: Optional[int] = None,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Creates a new student task or assignment in the tasks table.
    
    Args:
        title: The task title (e.g. 'Mathematics Assignment 1', 'Physics Revision').
        description: Optional notes or instructions.
        due_at: Optional deadline in ISO 8601 (e.g. '2026-11-05' or '2026-11-05T18:00:00Z').
        priority: 'low', 'medium', or 'high'. Default is 'medium'.
        estimated_minutes: Optional estimated effort in minutes (e.g. 60, 120).
    """
    from rams.services.tasks import create_task
    return create_task(
        title=title,
        description=description,
        due_at=due_at,
        priority=priority,
        estimated_minutes=estimated_minutes,
        db_path=db_path,
    )


def list_student_tasks(
    status: Optional[str] = None,
    priority: Optional[str] = None,
    search_term: Optional[str] = None,
    due_before: Optional[str] = None,
    due_after: Optional[str] = None,
    db_path: Optional[os.PathLike] = None,
) -> List[Dict[str, Any]]:
    """
    Lists student tasks with optional filtering.
    
    Args:
        status: Filter by status: 'pending', 'in_progress', 'completed', or 'all'.
        priority: Filter by priority: 'low', 'medium', 'high', or 'all'.
        search_term: Keyword to search in task title or description.
        due_before: ISO 8601 date to find tasks due on or before.
        due_after: ISO 8601 date to find tasks due on or after.
    """
    from rams.services.tasks import list_tasks
    return list_tasks(
        status=status,
        priority=priority,
        search_term=search_term,
        due_before=due_before,
        due_after=due_after,
        db_path=db_path,
    )


def get_student_task(task_id: int, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Retrieves details for a specific task by its ID.
    """
    from rams.services.tasks import get_task
    task = get_task(task_id, db_path=db_path)
    if not task:
        return {"found": False, "error": f"Task #{task_id} not found."}
    return {"found": True, "task": task}


def update_student_task(
    task_id: int,
    title: Optional[str] = None,
    description: Optional[str] = None,
    due_at: Optional[str] = None,
    priority: Optional[str] = None,
    status: Optional[str] = None,
    estimated_minutes: Optional[int] = None,
    clear_due_at: bool = False,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Updates one or more fields of an existing student task. Only specified fields are modified; all unmentioned fields remain unchanged.

    Args:
        task_id: The integer ID of the existing task to update.
        title: New title for the task (if updating title).
        description: New description or notes for the task.
        due_at: New deadline in ISO 8601 format (e.g. '2026-11-05' or '2026-11-05T18:00:00Z').
        priority: New priority: 'low', 'medium', or 'high'.
        status: New status: 'pending', 'in_progress', or 'completed'.
        estimated_minutes: New estimated effort in minutes (e.g. 60, 120).
        clear_due_at: Set to True if removing the deadline completely.
    """
    from rams.services.tasks import update_task
    return update_task(
        task_id=task_id,
        title=title,
        description=description,
        due_at=due_at,
        priority=priority,
        status=status,
        estimated_minutes=estimated_minutes,
        clear_due_at=clear_due_at,
        db_path=db_path,
    )


def complete_student_task(task_id: int, actual_minutes: Optional[int] = None, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Marks an existing student task as completed in the database.

    Args:
        task_id: The integer ID of the task to mark as completed.
        actual_minutes: How long it really took, only if the student said so. RAMS learns their pace from it.
    """
    from rams.services.tasks import complete_task, set_actual_time
    result = complete_task(task_id=task_id, db_path=db_path)
    if actual_minutes:
        set_actual_time(task_id, actual_minutes, db_path=db_path)
    return result


def delete_student_task(task_id: int, confirmed: bool = False, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Deletes a student task from the database.
    CRITICAL SAFETY REQUIREMENT: Requires confirmed=True. If confirmed is False, deletion is NOT performed and a confirmation requirement message is returned.

    Args:
        task_id: The integer ID of the task to delete.
        confirmed: Must be True ONLY when the student has explicitly confirmed deletion.
    """
    from rams.services.tasks import delete_task
    return delete_task(task_id=task_id, confirmed=confirmed, db_path=db_path)


def get_task_deadlines_summary(db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Analyzes pending and upcoming tasks against the current time.
    Returns counts and lists of:
    - overdue tasks
    - tasks due today
    - tasks due this week
    - upcoming tasks
    - tasks without deadlines
    - total estimated remaining work (hours and minutes)
    """
    from rams.services.tasks import analyze_task_deadlines
    return analyze_task_deadlines(db_path=db_path)


# ============================================================================
# Student Availability & Schedule Tools
# ============================================================================

def create_recurring_schedule(
    activity_name: str,
    days_of_week: Any,
    start_time: str,
    end_time: str,
    category: str = "other",
    recurrence_info: Optional[str] = "weekly",
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Creates a recurring weekly routine or schedule block (e.g. College 9 AM to 3 PM Mon-Fri, Gym 5 PM Mon/Wed/Fri, Study 7 PM to 10 PM).

    Args:
        activity_name: Name of the routine (e.g. 'College Classes', 'Gym Workout', 'Deep Work Study').
        days_of_week: Days active. Can be a list like ['monday', 'wednesday'] or string like 'Monday to Friday', 'weekdays', 'everyday'.
        start_time: Start time e.g. '09:00', '9 AM', '17:00', '5 PM'.
        end_time: End time e.g. '15:00', '3 PM', '18:00', '6 PM'.
        category: 'class', 'study', 'gym', 'sleep', 'commute', 'work', 'personal', or 'other'.
        recurrence_info: Notes on recurrence (default 'weekly').
    """
    from rams.services import availability as availability_service
    return availability_service.create_recurring_schedule(
        activity_name=activity_name,
        days_of_week=days_of_week,
        start_time=start_time,
        end_time=end_time,
        category=category,
        recurrence_info=recurrence_info,
        db_path=db_path,
    )


def list_recurring_schedules(
    day_of_week: Optional[str] = None,
    category: Optional[str] = None,
    db_path: Optional[os.PathLike] = None,
) -> List[Dict[str, Any]]:
    """
    Lists the student's recurring weekly schedules and routines, optionally filtered by day of week or category.
    """
    from rams.services import availability as availability_service
    return availability_service.list_recurring_schedules(
        day_of_week=day_of_week,
        category=category,
        db_path=db_path,
    )


def get_recurring_schedule(schedule_id: int, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Retrieves details for a specific recurring schedule by its integer ID.
    """
    from rams.services import availability as availability_service
    sched = availability_service.get_recurring_schedule(schedule_id=schedule_id, db_path=db_path)
    if not sched:
        return {"found": False, "error": f"Recurring schedule #{schedule_id} not found."}
    return {"found": True, "schedule": sched}


def update_recurring_schedule(
    schedule_id: int,
    activity_name: Optional[str] = None,
    category: Optional[str] = None,
    days_of_week: Optional[Any] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    recurrence_info: Optional[str] = None,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Updates one or more fields of an existing recurring schedule. Unmentioned fields remain unchanged.
    """
    from rams.services import availability as availability_service
    return availability_service.update_recurring_schedule(
        schedule_id=schedule_id,
        activity_name=activity_name,
        category=category,
        days_of_week=days_of_week,
        start_time=start_time,
        end_time=end_time,
        recurrence_info=recurrence_info,
        db_path=db_path,
    )


def delete_recurring_schedule(
    schedule_id: int,
    confirmed: bool = False,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Deletes a recurring schedule. Requires explicit confirmation (confirmed=True).
    """
    from rams.services import availability as availability_service
    return availability_service.delete_recurring_schedule(
        schedule_id=schedule_id,
        confirmed=confirmed,
        db_path=db_path,
    )


def create_one_time_commitment(
    activity_name: str,
    date: str,
    start_time: str,
    end_time: str,
    description: Optional[str] = None,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Creates a one-time scheduled event or commitment (e.g. Doctor appointment on Nov 5 from 10 AM to 11 AM, College Hackathon on Nov 8).

    Args:
        activity_name: Name of commitment (e.g. 'Doctor Appointment', 'Department Seminar').
        date: Specific date in YYYY-MM-DD or 'tomorrow'/'today'.
        start_time: Start time e.g. '10:00', '10 AM', '14:00'.
        end_time: End time e.g. '11:00', '11 AM', '17:00'.
        description: Optional notes or location.
    """
    from rams.services import availability as availability_service
    return availability_service.create_one_time_commitment(
        activity_name=activity_name,
        date=date,
        start_time=start_time,
        end_time=end_time,
        description=description,
        db_path=db_path,
    )


def list_one_time_commitments(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    target_date: Optional[str] = None,
    db_path: Optional[os.PathLike] = None,
) -> List[Dict[str, Any]]:
    """
    Lists one-time commitments ordered chronologically by date and time.
    """
    from rams.services import availability as availability_service
    return availability_service.list_one_time_commitments(
        date_from=date_from,
        date_to=date_to,
        target_date=target_date,
        db_path=db_path,
    )


def set_calendar_event_use(event_name: str, treat_as: str) -> Dict[str, Any]:
    """
    Sets what a synced calendar event means to the student. Applies to every event with that name.

    Args:
        event_name: The event's name, or enough of it to be unique.
        treat_as: 'busy' keeps the time free, 'study' uses it for study sessions, 'ignore' if the student does not attend.
    """
    from rams.services import calendar_sync
    result = calendar_sync.choose(event_name, treat_as)
    return {**result, "note": "New plans follow this. Offer to replan the week if there is a plan."}


def set_study_habits(
    study_from: Optional[str] = None,
    study_until: Optional[str] = None,
    hours_per_day: Optional[float] = None,
    session_minutes: Optional[int] = None,
    break_minutes: Optional[int] = None,
    days_off: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Saves how the student likes to study. Every later plan follows it. Give only what they want to change.

    Args:
        study_from: When they start studying, HH:MM.
        study_until: When they stop, HH:MM. It may be past midnight, such as 02:00.
        hours_per_day: The most they want to study in one day.
        session_minutes: Their longest study session in minutes.
        break_minutes: Minutes of break between sessions.
        days_off: Every weekday without study, such as ['sunday']. An empty list means no days off.
    """
    from rams.services import habits
    given = {"study_start": study_from, "study_end": study_until, "study_hours": hours_per_day, "session_minutes": session_minutes,
             "break_minutes": break_minutes, "days_off": days_off}
    changes = {key: value for key, value in given.items() if value is not None}
    if not changes:
        raise ValueError("Say what to change.")
    return {"habits": habits.describe(habits.save_habits(changes)), "note": "New plans follow this. Offer to replan the week if there is a plan."}


def get_one_time_commitment(commitment_id: int, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Retrieves details for a specific one-time commitment by its ID.
    """
    from rams.services import availability as availability_service
    commit = availability_service.get_one_time_commitment(commitment_id=commitment_id, db_path=db_path)
    if not commit:
        return {"found": False, "error": f"One-time commitment #{commitment_id} not found."}
    return {"found": True, "commitment": commit}


def update_one_time_commitment(
    commitment_id: int,
    activity_name: Optional[str] = None,
    description: Optional[str] = None,
    date: Optional[str] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Updates one or more fields of an existing one-time commitment.
    """
    from rams.services import availability as availability_service
    return availability_service.update_one_time_commitment(
        commitment_id=commitment_id,
        activity_name=activity_name,
        description=description,
        date=date,
        start_time=start_time,
        end_time=end_time,
        db_path=db_path,
    )


def delete_one_time_commitment(
    commitment_id: int,
    confirmed: bool = False,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Deletes a one-time commitment. Requires explicit confirmation (confirmed=True).
    """
    from rams.services import availability as availability_service
    return availability_service.delete_one_time_commitment(
        commitment_id=commitment_id,
        confirmed=confirmed,
        db_path=db_path,
    )


def get_daily_availability(
    target_date_or_day: str,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Retrieves the complete schedule and availability breakdown for a given date (e.g. '2026-11-05') or day name (e.g. 'Friday', 'tomorrow').
    Combines regular recurring routines and any one-time commitments into a single chronological timeline.
    """
    from rams.services import availability as availability_service
    return availability_service.get_daily_availability(
        target_date_or_day=target_date_or_day,
        db_path=db_path,
    )


def get_weekly_availability_overview(db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Returns an overview of the student's recurring weekly routine (Monday to Sunday) and upcoming commitments.
    """
    from rams.services import availability as availability_service
    return availability_service.get_weekly_availability_overview(db_path=db_path)


# ============================================================================
# Weekly Planning Tools
# ============================================================================

def generate_weekly_plan(
    week_start_date: Optional[str] = None,
    session_max_minutes: Optional[int] = None,
    break_minutes: Optional[int] = None,
    max_study_hours_per_day: Optional[float] = None,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Generates an intelligent weekly study plan based on the student's actual pending tasks
    and their real availability (recurring routines + one-time commitments).
    The plan respects all blocked time (classes, sleep, gym, etc.) and never schedules
    study sessions during those periods. Large tasks are split into sessions.

    Args:
        week_start_date: 'this week' (from now until Sunday), 'next week', or a Monday as YYYY-MM-DD.
            Use 'this week' when the student says 'plan my week'. Defaults to the coming Monday.
        session_max_minutes: Longest study session in minutes, for this plan only. Leave out to use the student's saved habits.
        break_minutes: Minutes between sessions, for this plan only. Leave out to use the saved habits.
        max_study_hours_per_day: Most study in a day, for this plan only. Leave out to use the saved habits.
    """
    from rams.services import planning as planning_service
    return planning_service.generate_weekly_plan(
        week_start_date=week_start_date,
        session_max_minutes=session_max_minutes,
        break_minutes=break_minutes,
        max_study_hours_per_day=max_study_hours_per_day,
        db_path=db_path,
        keep_active_plan=True,  # the accepted plan stays until the student approves this one
    )


def get_current_plan(db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Retrieves the current active (or most recent draft) weekly study plan,
    including all scheduled sessions and summary statistics.
    """
    from rams.services import planning as planning_service
    plan = (planning_service.get_plan_covering(today_local().isoformat(), db_path=db_path)
            or planning_service.get_active_plan(db_path=db_path))
    if not plan:
        return {"found": False, "message": "No study plan found. Generate one with generate_weekly_plan."}
    return {"found": True, "plan": plan, "summary_text": planning_service.get_plan_summary_text(plan)}


def activate_weekly_plan(plan_id: int, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Activates a generated weekly study plan (changes status from 'draft' to 'active').
    The student should review the plan and call this once they accept it.

    Args:
        plan_id: The integer ID of the plan to activate (from generate_weekly_plan output).
    """
    from rams.services import planning as planning_service
    return planning_service.activate_plan(plan_id=plan_id, db_path=db_path)


def get_today_study_sessions(
    target_date: Optional[str] = None,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Returns the study sessions scheduled for today (or a specific date) from the active plan.
    Useful for answering: 'What should I study today?' or 'What do I have planned for tomorrow?'

    Args:
        target_date: Date in YYYY-MM-DD, 'today', or 'tomorrow'. Defaults to today.
    """
    from rams.services import planning as planning_service
    date_str = target_date or "today"
    sessions = planning_service.get_daily_plan_sessions(target_date=date_str, db_path=db_path)
    minutes = sum(s["duration_minutes"] for s in sessions if s["status"] in ("scheduled", "completed"))
    return {"total_study_time": f"{minutes // 60}h {minutes % 60:02d}m", "sessions": sessions}


def get_unscheduled_tasks_tool(db_path: Optional[os.PathLike] = None) -> List[Dict[str, Any]]:
    """
    Returns a list of pending tasks that have not been scheduled in the current study plan.
    """
    from rams.services import planning as planning_service
    return planning_service.get_unscheduled_tasks(db_path=db_path)


def complete_study_session(session_id: int, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Marks a study session as completed in the plan.
    IMPORTANT: This does NOT automatically mark the underlying task as completed.
    Completing a study session and completing a task are separate actions.

    Args:
        session_id: The integer ID of the study session to mark as completed.
    """
    from rams.services import planning as planning_service
    return planning_service.complete_session(session_id=session_id, db_path=db_path)


def remove_study_session(
    session_id: int,
    confirmed: bool = False,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Removes a study session from the current plan. Requires explicit confirmation.

    Args:
        session_id: The integer ID of the session to remove.
        confirmed: Must be True when the student has confirmed removal.
    """
    from rams.services import planning as planning_service
    return planning_service.remove_session(session_id=session_id, confirmed=confirmed, db_path=db_path)


def move_study_session(
    session_id: int,
    new_date: str,
    new_start_time: str,
    new_end_time: str,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Moves a scheduled study session to a new date and time slot.
    Validates there is no overlap with other sessions.

    Args:
        session_id: The integer ID of the session to move.
        new_date: New date in YYYY-MM-DD, 'today', or 'tomorrow'.
        new_start_time: New start time (e.g. '18:00', '6 PM').
        new_end_time: New end time (e.g. '19:30', '7:30 PM').
    """
    from rams.services import planning as planning_service
    return planning_service.move_session(
        session_id=session_id,
        new_date=new_date,
        new_start_time=new_start_time,
        new_end_time=new_end_time,
        db_path=db_path,
    )


# ============================================================================
# Opportunity Discovery Tools
# ============================================================================

def discover_student_opportunities(
    query: str,
    opportunity_type: str = "hackathon",
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Finds hackathons, competitions or internships that are still open on Unstop and Devpost, and saves them.

    Args:
        query: Topic words, such as "machine learning". For internships it may also contain a city and
            the conditions "paid", "remote" and "part time".
        opportunity_type: hackathon, internship, coding_competition, student_competition or innovation_challenge.
    """
    from rams.services.opportunities import discover_opportunities
    return discover_opportunities(query=query, opportunity_type=opportunity_type, db_path=db_path)


def list_saved_opportunities(
    opportunity_type: Optional[str] = None,
    query: Optional[str] = None,
    platform: Optional[str] = "Both platforms",
    limit: int = 50,
    db_path: Optional[os.PathLike] = None,
) -> List[Dict[str, Any]]:
    """Lists opportunities already saved by a successful discovery run."""
    from rams.services.opportunities import list_opportunities
    return list_opportunities(opportunity_type=opportunity_type, query=query, platform=platform, limit=limit, db_path=db_path)


# ============================================================================
# Eligibility Engine Tools
# ============================================================================

def evaluate_opportunity_eligibility(
    opportunity_id: int,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Evaluates whether the student is eligible for a saved opportunity.

    Compares the opportunity's eligibility requirements (education level, region,
    required skills, team size, deadlines) against the student's profile stored
    in RAMS memories. Returns a transparent, evidence-based outcome:

      - eligible          All checked criteria pass.
      - ineligible        At least one criterion definitively disqualifies.
      - needs_more_info   Missing data prevents a confident answer.

    Each criterion includes an explanation and the evidence from both sides.

    Args:
        opportunity_id: The integer ID of the saved opportunity to evaluate.
    """
    from rams.services.eligibility import evaluate_eligibility
    return evaluate_eligibility(opportunity_id=opportunity_id, db_path=db_path)


def list_eligibility_evaluations_tool(
    outcome: Optional[str] = None,
    db_path: Optional[os.PathLike] = None,
) -> List[Dict[str, Any]]:
    """
    Lists all persisted eligibility evaluations previously computed by RAMS.
    Optionally filter by outcome ('eligible', 'ineligible', 'needs_more_info').

    Args:
        outcome: Optional filter. One of 'eligible', 'ineligible', 'needs_more_info'.
    """
    from rams.services.eligibility import list_eligibility_evaluations
    return list_eligibility_evaluations(outcome=outcome, db_path=db_path)


# ============================================================================
# Personalized Opportunity Ranking Engine Tools
# ============================================================================

def rank_student_opportunities_tool(
    weights: Optional[Dict[str, float]] = None,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Ranks discovered opportunities for the student using a transparent 6-dimension
    scoring model (eligibility 25, interests 20, skills 15, deadline 15, learning value 15, workload 10).
    """
    from rams.services import ranking as ranking_service
    return ranking_service.rank_student_opportunities(weights=weights, active_only=True, db_path=db_path)


def list_ranked_opportunities_tool(
    category: Optional[str] = None,
    min_score: Optional[float] = None,
    limit: Optional[int] = None,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Retrieves ranked opportunities, optionally filtered by category or minimum score.
    """
    from rams.services import ranking as ranking_service
    return ranking_service.list_ranked_opportunities(
        category=category, min_score=min_score, limit=limit, active_only=True, db_path=db_path
    )


def explain_opportunity_ranking_tool(
    opportunity_id: int,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Provides a detailed transparent explanation of why an opportunity received its score.
    """
    from rams.services import ranking as ranking_service
    return ranking_service.explain_opportunity_ranking(
        opportunity_id=opportunity_id, db_path=db_path
    )


def refresh_opportunity_ranking_tool(
    opportunity_id: Optional[int] = None,
    db_path: Optional[os.PathLike] = None,
) -> Dict[str, Any]:
    """
    Recalculates ranking for an opportunity or all opportunities when student profile or workload changes.
    """
    from rams.services import ranking as ranking_service
    return ranking_service.refresh_opportunity_ranking(
        opportunity_id=opportunity_id, db_path=db_path
    )


# ============================================================================
# MVP Tools: capacity, pipeline, replanning and teams
# ============================================================================

def check_opportunity_capacity(opportunity_id: int, estimated_hours: Optional[float] = None, already_registered: bool = False, weekly_hours: Optional[float] = None, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Checks whether the student has time for a saved opportunity, and which existing tasks would slip.
    Call for 'Do I have time for this hackathon?' or internship. Saves nothing.

    Args:
        opportunity_id: ID of the saved opportunity.
        estimated_hours: The student's own estimate of the work, or of the time to apply for an internship. Omit to use a usual figure.
        already_registered: True if the student has already signed up or applied.
        weekly_hours: Internships only: hours a week once it starts. Pass it only if the student stated a number; never guess.
    """
    from rams.services.pipeline import check_capacity
    return check_capacity(opportunity_id, estimated_hours, already_registered, db_path=db_path, weekly_hours=weekly_hours)


def pursue_opportunity(opportunity_id: int, estimated_hours: Optional[float] = None, already_registered: bool = False, confirmed: bool = False, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Requests adding an opportunity's tasks (register, plan, build, submit) to the student's task list.
    Nothing is added until the student clicks Confirm in the app.

    Args:
        opportunity_id: ID of the saved opportunity.
        estimated_hours: The student's own estimate of the work. Omit to assume 20 hours.
        already_registered: True if the student has already signed up.
    """
    from rams.services.pipeline import pursue
    return pursue(opportunity_id, estimated_hours, already_registered, confirmed, db_path=db_path)


def set_opportunity_stage(opportunity_id: int, stage: str, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Records where the student is with an opportunity.

    Args:
        opportunity_id: ID of the saved opportunity.
        stage: discovered, interested, evaluating, registered, in_progress, submitted or skipped.
            For an internship: interested, applied, interview, offer or closed.
    """
    from rams.services.pipeline import set_stage
    return set_stage(opportunity_id, stage, db_path=db_path)


def write_draft(kind: str, request: str, opportunity_id: Optional[int] = None, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Writes an application note or email from the student's profile and saves it on the Drafts page. It does not send it.
    `problems` lists claims RAMS could not trace to the student's facts.

    Args:
        kind: application (a note applying for a role), follow_up (after applying), question (to an organiser), or email (anything else).
        request: What the student wants said, with every fact they gave, in their own words. Add nothing they did not say.
        opportunity_id: ID of the saved opportunity. Needed for every kind except email.
    """
    from rams.ai import writer
    from rams.ai.runtime import ACTIVE_AI
    from rams.services import drafts
    from rams.services.opportunities import get_opportunity
    if kind not in drafts.KINDS:
        raise ValueError(f"kind must be one of: {', '.join(drafts.KINDS)}.")
    if not ACTIVE_AI.get():
        raise ValueError("Drafts need an AI provider.")
    provider, model, key = ACTIVE_AI.get()
    opp = get_opportunity(opportunity_id, db_path=db_path) if opportunity_id else None
    draft = writer.write(kind, request, opp, provider, model, key, db_path)
    draft_id = drafts.save(kind, draft["subject"], draft["body"], request, opportunity_id, db_path)
    return {"draft_id": draft_id, "sent": False, **draft, "problems": drafts.check(f"{draft['subject']}\n{draft['body']}", request, opp, db_path)}


def replan_week(db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Proposes a new plan for the rest of this week after missed sessions or changed deadlines.
    The current plan stays active until activate_weekly_plan is called with the new plan ID.
    """
    from rams.services import planning as planning_service
    return planning_service.replan_week(db_path=db_path)


def what_should_i_do_now(db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """Returns the single most useful thing for the student to do right now, with the reason."""
    from rams.services import planning as planning_service
    return planning_service.what_now(db_path=db_path)


def get_team_overview(team_id: Optional[int] = None, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Shows a team's members, workload, tasks and problems. Omit team_id to list all teams.

    Args:
        team_id: ID of the team.
    """
    from rams.services import teams as team_service
    from rams.services import shared_teams
    if team_id is None:
        return {"teams": shared_teams.everything(db_path)}
    return team_service.team_overview(*shared_teams.locate(team_id, db_path))


def find_team_meeting_times(team_id: int, min_minutes: int = 60, min_members: Optional[int] = None, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Finds weekly windows when team members are free together.

    Args:
        team_id: ID of the team.
        min_minutes: Shortest useful meeting in minutes.
        min_members: How many members must be free. Omit to require everyone.
    """
    from rams.services import shared_teams, teams as team_service
    team, place = shared_teams.locate(team_id, db_path)
    return team_service.shared_windows(team, min_minutes, min_members, place)


def add_team_task(team_id: int, title: str, estimated_minutes: int = 60, due_date: Optional[str] = None, owner_id: Optional[int] = None, depends_on_id: Optional[int] = None, db_path: Optional[os.PathLike] = None) -> Dict[str, Any]:
    """
    Adds a task to a team.

    Args:
        team_id: ID of the team.
        title: What needs doing.
        estimated_minutes: Estimated effort in minutes.
        due_date: YYYY-MM-DD.
        owner_id: ID of the member responsible.
        depends_on_id: ID of a team task that must finish first.
    """
    from rams.services import shared_teams, teams as team_service
    team, place = shared_teams.locate(team_id, db_path)
    return team_service.add_task(team, title, estimated_minutes, due_date, owner_id, depends_on_id, place)


def suggest_team_task_owners(team_id: int, db_path: Optional[os.PathLike] = None) -> List[Dict[str, Any]]:
    """
    Suggests owners for unowned team tasks by skill and spare time. Saves nothing; the student assigns them in the app.

    Args:
        team_id: ID of the team.
    """
    from rams.services import shared_teams, teams as team_service
    return team_service.suggest_owners(*shared_teams.locate(team_id, db_path))


# Registered tool map
TOOLS_REGISTRY: Dict[str, Callable[..., Any]] = {
    "calculate": calculate,
    "get_current_time": get_current_time,
    "search_rams_memory": search_rams_memory,
    "create_student_task": create_student_task,
    "list_student_tasks": list_student_tasks,
    "get_student_task": get_student_task,
    "update_student_task": update_student_task,
    "complete_student_task": complete_student_task,
    "delete_student_task": delete_student_task,
    "get_task_deadlines_summary": get_task_deadlines_summary,
    "create_recurring_schedule": create_recurring_schedule,
    "list_recurring_schedules": list_recurring_schedules,
    "get_recurring_schedule": get_recurring_schedule,
    "update_recurring_schedule": update_recurring_schedule,
    "delete_recurring_schedule": delete_recurring_schedule,
    "create_one_time_commitment": create_one_time_commitment,
    "list_one_time_commitments": list_one_time_commitments,
    "set_calendar_event_use": set_calendar_event_use,
    "set_study_habits": set_study_habits,
    "get_one_time_commitment": get_one_time_commitment,
    "update_one_time_commitment": update_one_time_commitment,
    "delete_one_time_commitment": delete_one_time_commitment,
    "get_daily_availability": get_daily_availability,
    "get_weekly_availability_overview": get_weekly_availability_overview,
    # --- Weekly Planner ---
    "generate_weekly_plan": generate_weekly_plan,
    "get_current_plan": get_current_plan,
    "activate_weekly_plan": activate_weekly_plan,
    "get_today_study_sessions": get_today_study_sessions,
    "get_unscheduled_tasks": get_unscheduled_tasks_tool,
    "complete_study_session": complete_study_session,
    "remove_study_session": remove_study_session,
    "move_study_session": move_study_session,
    "discover_student_opportunities": discover_student_opportunities,
    "list_saved_opportunities": list_saved_opportunities,
    "evaluate_opportunity_eligibility": evaluate_opportunity_eligibility,
    "list_eligibility_evaluations": list_eligibility_evaluations_tool,
    # --- Personalized Opportunity Ranking ---
    "rank_student_opportunities": rank_student_opportunities_tool,
    "list_ranked_opportunities": list_ranked_opportunities_tool,
    "explain_opportunity_ranking": explain_opportunity_ranking_tool,
    "refresh_opportunity_ranking": refresh_opportunity_ranking_tool,
    # --- MVP ---
    "check_opportunity_capacity": check_opportunity_capacity,
    "pursue_opportunity": pursue_opportunity,
    "set_opportunity_stage": set_opportunity_stage,
    "write_draft": write_draft,
    "replan_week": replan_week,
    "what_should_i_do_now": what_should_i_do_now,
    "get_team_overview": get_team_overview,
    "find_team_meeting_times": find_team_meeting_times,
    "add_team_task": add_team_task,
    "suggest_team_task_owners": suggest_team_task_owners,
}


def execute_tool(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """
    Executes a registered tool honestly and returns structured output.
    If the tool fails, it returns an honest error message without crashing.
    """
    if tool_name not in TOOLS_REGISTRY:
        return {
            "success": False,
            "error": f"Tool '{tool_name}' is not registered in RAMS tools.",
        }

    func = TOOLS_REGISTRY[tool_name]
    try:
        result = func(**args)
        return {
            "success": True,
            "result": result,
        }
    except Exception as e:
        # Honest reporting of failure
        return {
            "success": False,
            "error": f"Tool execution failed for '{tool_name}': {str(e)}",
        }
