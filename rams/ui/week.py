"""The study plan: a week grid, proposals to approve, and session changes."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, Optional

import streamlit as st

from rams.services import planning
from rams.services.availability import list_one_time_commitments, list_recurring_schedules
from rams.services.calendar_export import plan_to_ics
from rams.timeutil import today_local
from rams.ui.common import (
    as_time, attempt, busy_items, clock, confirm, duration, escape, header, nice_day, notify, page_link, week_grid,
)


def session_label(s: Dict[str, Any]) -> str:
    return f"{nice_day(s['date'])}, {s['start_time']}–{s['end_time']}: **{escape(s.get('task_title') or 'Study')}**"


def proposal_card(day: str) -> bool:
    """Shows a drafted plan with what it changes. Returns True when there is one."""
    draft = planning.get_proposal(day)
    if not draft:
        return False
    with st.container(border=True):
        st.markdown("#### Proposed plan")
        if not draft["sessions"]:
            st.write("Nothing needs scheduling that week.")
        elif not draft["added"] and not draft["removed"]:
            st.write("Your current plan already covers everything. Nothing would change.")
        else:
            st.write(f"{len(draft['added'])} new sessions" + (f", {len(draft['removed'])} replaced" if draft["removed"] else "")
                     + f". {duration(draft['total_scheduled_minutes'])} of study in total.")
        for s in draft["added"][:12]:
            st.markdown(f":green[:material/add:] {session_label(s)}")
        for s in draft["removed"][:12]:
            st.markdown(f":gray[:material/remove: {session_label(s)}]")
        hidden = max(0, len(draft["added"]) - 12) + max(0, len(draft["removed"]) - 12)
        if hidden:
            st.caption(f"And {hidden} more changes.")
        if draft["overload_warning"]:
            st.warning(draft["overload_warning"], icon=":material/warning:")
        with st.container(horizontal=True):
            if st.button("Use this plan", type="primary", key=f"plan_use_{draft['id']}"):
                planning.activate_plan(draft["id"])
                notify("Your plan is updated.")
            if st.button("Discard", key=f"plan_drop_{draft['id']}"):
                planning.archive_plan(draft["id"])
                notify("Proposal discarded.")
    return True


def render() -> None:
    header("Week plan", "Your study sessions, fitted around classes and commitments.")
    this_monday = today_local() - timedelta(days=today_local().weekday())
    choice = st.segmented_control("Week", ["This week", "Next week"], default="This week", key="week_choice", label_visibility="collapsed") or "This week"
    monday = this_monday if choice == "This week" else this_monday + timedelta(days=7)
    # Any day of the week finds its plan.
    day = monday.isoformat()

    plan = planning.get_plan_covering(day)
    active: Optional[Dict[str, Any]] = plan if plan and plan["status"] == "active" else None
    with st.container(horizontal=True):
        make = st.button("Replan" if active else "Make a plan", type="secondary" if active else "primary", icon=":material/auto_awesome:")
        with st.popover("Options", icon=":material/tune:"):
            longest = st.slider("Longest session (minutes)", 30, 180, 90, 15)
            rest = st.slider("Break between sessions (minutes)", 0, 60, 15, 5)
            limit = st.slider("Most study per day (hours)", 1.0, 12.0, 8.0, 0.5)
        if active and any(s["status"] == "scheduled" for s in active["sessions"]):
            st.download_button("Add to my calendar", plan_to_ics(active), file_name=f"rams-{active['week_start']}.ics", mime="text/calendar",
                               icon=":material/download:", help="Downloads an .ics file for Google Calendar, Apple Calendar or Outlook.")
    if make:
        if choice == "This week" and active and (longest, rest, limit) == (90, 15, 8.0):
            planning.replan_week()  # also keeps sessions moved by hand
        else:
            keep = [s for s in (active or {}).get("sessions", []) if s["is_manual"] and s["status"] == "scheduled"
                    and s["date"] >= today_local().isoformat()]
            planning.generate_weekly_plan(day if choice == "Next week" else "this week", session_max_minutes=longest,
                                          break_minutes=rest, max_study_hours_per_day=limit, keep_active_plan=True, fixed_sessions=keep)
        st.rerun()

    proposal_card(day)
    recurring = list_recurring_schedules()
    commitments = list_one_time_commitments(date_from=day, date_to=(monday + timedelta(days=6)).isoformat())
    if not recurring:
        with st.container(border=True):
            st.write("RAMS does not know when you have classes yet, so it treats every hour as free.")
            page_link("routine", "Add your routine")

    items = busy_items(recurring, commitments, monday)
    for s in (active or {}).get("sessions", []):
        items.append({"day": (date.fromisoformat(s["date"]) - monday).days, "start": s["start_time"], "end": s["end_time"],
                      "title": s.get("task_title") or "Study", "kind": {"scheduled": "study", "completed": "done"}.get(s["status"], "skipped")})
    week_grid(items, monday)

    if active:
        _sessions(active)


def _sessions(plan: Dict[str, Any]) -> None:
    if plan["overload_warning"]:
        st.warning(plan["overload_warning"], icon=":material/warning:")
    waiting = [s for s in plan["sessions"] if s["status"] == "scheduled"]
    st.subheader("Sessions to do")
    if not waiting:
        st.write("Every session this week is done." if plan["sessions"] else "This plan has no sessions.")
    for s in waiting:
        text, buttons = st.columns([3, 2], vertical_alignment="center")
        text.markdown(session_label(s))
        with buttons.container(horizontal=True, horizontal_alignment="right"):
            if st.button("Done", key=f"wk_done_{s['id']}", icon=":material/check:"):
                planning.complete_session(s["id"])
                notify("Session done.")
            if st.button("Move", key=f"wk_move_{s['id']}"):
                _move(s)
            if st.button("Remove", key=f"wk_rm_{s['id']}"):
                confirm(f"Remove the {s['start_time']} session for “{escape(s.get('task_title') or 'Study')}”? The task itself stays.",
                        lambda s=s: planning.remove_session(s["id"], confirmed=True), "Session removed.", "Remove")


@st.dialog("Move session")
def _move(s: Dict[str, Any]) -> None:
    st.markdown(session_label(s))
    with st.form("move_session", border=False):
        day = st.date_input("Day", date.fromisoformat(s["date"]), min_value=min(today_local(), date.fromisoformat(s["date"])))
        a, b = st.columns(2)
        start = a.time_input("From", as_time(s["start_time"]))
        end = b.time_input("To", as_time(s["end_time"]))
        if st.form_submit_button("Move", type="primary"):
            attempt(lambda: planning.move_session(s["id"], day.isoformat(), clock(start), clock(end)), "Session moved.")
