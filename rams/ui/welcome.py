"""First-time setup: three short steps that end with a real plan. Every step can be skipped."""
from __future__ import annotations

from datetime import timedelta

import streamlit as st

from rams.services import calendar_sync, planning
from rams.services.availability import list_recurring_schedules
from rams.services.settings import get_settings, save_settings
from rams.services.tasks import list_tasks
from rams.timeutil import today_local
from rams.ui import routine, study_hours, tasks
from rams.ui.common import duration, escape, go, nice_day, page_link

FINISHED = 4


def step() -> int:
    """The step to show, or 0 when there is nothing to set up. Anyone who already has data is not a new student."""
    saved = get_settings()["setup_step"]
    if saved == 0:
        return 0 if list_tasks(status="all", limit=1) or list_recurring_schedules() or calendar_sync.links() else 1
    return saved if saved < FINISHED else 0


def _to(number: int) -> None:
    save_settings({"setup_step": number})


def resume_link() -> None:
    """Shown on other pages, so an import or a calendar connection leads back to the setup."""
    saved = get_settings()["setup_step"]
    if 0 < saved < FINISHED:
        page_link("today", f"Back to setup, step {saved} of 3", "arrow_back")


def _finish() -> None:
    """Drafts this week, or next week when this one has no room left. The student approves it on the page that opens."""
    _to(FINISHED)
    if planning.generate_weekly_plan("this week", keep_active_plan=True)["sessions"]:
        st.rerun()
    monday = today_local() - timedelta(days=today_local().weekday())
    empty = planning.get_proposal(monday.isoformat())
    if empty:
        planning.archive_plan(empty["id"])
    planning.generate_weekly_plan("next week", keep_active_plan=True)
    st.session_state["week_choice"] = "Next week"
    go("week")


def _tasks_step() -> None:
    st.subheader("What do you need to get done?")
    st.write("Add an assignment, an exam to prepare for, or anything else that takes time. Two or three are enough to start.")
    tasks.add_form()
    added = list_tasks(status="pending", limit=50)
    for task in added[:8]:
        st.markdown(f":green[:material/check_circle:] **{escape(task['title'])}** :gray[:small[{nice_day(task['due_at'])} · {duration(task['estimated_minutes'])}]]")
    if len(added) > 8:
        st.caption(f"And {len(added) - 8} more.")
    if st.button("Make my plan", type="primary" if added else "secondary", disabled=not added, icon=":material/auto_awesome:"):
        _finish()


def _week_step() -> None:
    st.subheader("What is already fixed in your week?")
    st.write("Classes, a job, training. RAMS plans around them. If your days are open, just continue.")
    with st.container(horizontal=True):
        page_link("import", "Import a timetable", "upload_file")
        page_link("settings", "Connect an online calendar", "sync")
    with st.expander("Add one by hand", icon=":material/add:"):
        routine.weekly_form()
    for r in list_recurring_schedules()[:12]:
        days = "Every day" if len(r["days_list"]) == 7 else ", ".join(d[:3].title() for d in r["days_list"])
        st.markdown(f":green[:material/check_circle:] **{escape(r['activity_name'])}** :gray[:small[{days} · {r['start_time']}–{r['end_time']}]]")
    if calendar_sync.links():
        st.markdown(":green[:material/check_circle:] **Online calendar connected**")
    if st.button("Continue", type="primary"):
        _to(3)
        st.rerun()


def render(number: int) -> None:
    st.title("Welcome to RAMS" if number == 1 else "Set up RAMS")
    st.progress(number / 3, f"Step {number} of 3")
    if number == 1:
        st.subheader("When do you like to study?")
        st.write("RAMS only plans study inside these hours. You can change them any time on the Week plan.")
        study_hours.form("Continue", "Study hours saved.", then=lambda: _to(2))
    else:
        (_week_step if number == 2 else _tasks_step)()
    with st.container(horizontal=True):
        if number > 1 and st.button("Back", type="tertiary"):
            _to(number - 1)
            st.rerun()
        if st.button("Skip setup", type="tertiary"):
            _to(FINISHED)
            st.rerun()
