"""The first page: what to do now, today's timeline and what is due."""
from __future__ import annotations

import streamlit as st

from rams.services import habits, planning
from rams.services.availability import get_daily_availability, list_recurring_schedules
from rams.services.profile import get_profile
from rams.services.settings import get_settings, save_settings
from rams.services.tasks import analyze_task_deadlines, get_task, list_tasks
from rams.timeutil import now_local
from rams.ui import welcome
from rams.ui.common import ask_time_taken, duration, escape, finish_task, nice_day, notify, page_link, pending_approvals, row
from rams.ui.week import proposal_card


def _setup_steps(plan) -> None:
    profile = get_profile()
    steps = [
        (habits.are_set(), "Say when you like to study", "week"),
        (bool(list_recurring_schedules()), "Import or add your classes and routine", "import"),
        (bool(list_tasks(status="all", limit=1)), "Add what you need to get done", "tasks"),
        (bool(plan), "Make your first week plan", "week"),
        (bool(profile["education"] and profile["skills"] and profile["interests"]), "Tell RAMS about you, for better matches", "about"),
    ]
    if all(done for done, _, _ in steps) or get_settings()["hide_setup"]:
        return
    with st.container(border=True):
        st.markdown(f"**Set up RAMS** · {sum(done for done, _, _ in steps)} of {len(steps)} done")
        for done, label, page in steps:
            if done:
                st.markdown(f":green[:material/check_circle:] :gray[{label}]")
            else:
                page_link(page, label, "radio_button_unchecked")
        if st.button("Hide this list", type="tertiary"):
            save_settings({"hide_setup": True})
            st.rerun()


def _do_now() -> None:
    card = planning.what_now()
    with st.container(border=True):
        st.caption("DO THIS NOW")
        if card["action"] not in ("task", "session"):
            title = {"busy": "You're busy right now", "rest": "Take a break", "free": "You're all caught up"}[card["action"]]
            st.markdown(f"### {card.get('title') or title}")
            st.write(escape(card["reason"]))
            if card.get("title"):
                page_link("tasks", "Add a task", "add")
            return
        st.markdown(f"### {escape(card['title'])}")
        st.write(f"{duration(card['minutes'])}. {card['reason']}")
        with st.container(horizontal=True):
            if card["action"] == "session" and st.button("Session done", type="primary", icon=":material/check:"):
                planning.complete_session(card["session_id"])
                notify("Session done.")
            if card.get("task_id") and st.button("Whole task finished" if card["action"] == "session" else "I finished it", type="secondary" if card["action"] == "session" else "primary"):
                finish_task(get_task(card["task_id"]), "Task finished. Nice work.")


def _timeline(day: str, plan) -> None:
    st.subheader("Today's schedule")
    rows = [(e["start_time"], e["end_time"], e["title"], None) for e in get_daily_availability(day)["events"]]
    if plan and plan["status"] == "active":
        rows += [(s["start_time"], s["end_time"], s.get("task_title") or "Study", s) for s in plan["sessions"] if s["date"] == day]
    if not rows:
        st.write("Nothing scheduled today.")
    for number, (start, end, title, session) in enumerate(sorted(rows, key=lambda r: r[:2])):
        when, what, action = row(f"today-{number}", [2.6, 5, 2])
        when.markdown(f":gray[:small[{start}–{end}]]")
        if session is None:
            what.markdown(escape(title))
        elif session["status"] == "scheduled":
            what.markdown(f":material/menu_book: **{escape(title)}**")
            if action.button("Done", key=f"today_done_{session['id']}"):
                planning.complete_session(session["id"])
                notify("Session done.")
        else:
            what.markdown(f":gray[:material/{'check' if session['status'] == 'completed' else 'redo'}: {escape(title)}]")


def _deadlines() -> None:
    st.subheader("Coming up")
    d = analyze_task_deadlines()
    shown = [(t, "red") for t in d["overdue"]] + [(t, "orange") for t in d["due_today"]] + [(t, "gray") for t in d["due_this_week"]]
    if not shown:
        st.write("Nothing is due in the next 7 days.")
    for task, color in shown[:8]:
        due = nice_day(task["due_at"])
        due = due.lower() if due in ("Today", "Tomorrow", "Yesterday") else due
        st.markdown(f"**{escape(task['title'])}**  \n:{color}[{'Overdue, was due ' + due if color == 'red' else 'Due ' + due}]")
    if len(shown) > 8:
        st.caption(f"And {len(shown) - 8} more.")
    page_link("tasks", "All tasks")


def render() -> None:
    new = welcome.step()
    if new:
        welcome.render(new)
        return
    now = now_local()
    day = now.date().isoformat()
    st.title(f"{now:%A}, {now.day} {now:%B}")
    pending_approvals()
    ask_time_taken()
    plan = planning.get_plan_covering(day)

    _do_now()
    if not proposal_card(day):
        missed, clashes = planning.get_missed_sessions(), planning.get_clashing_sessions()
        if missed or clashes:
            with st.container(border=True):
                if missed:
                    st.markdown(f":material/history: You missed {len(missed)} session{'s' if len(missed) != 1 else ''}. "
                                f"RAMS can move that work into the time you have left this week.")
                for s in clashes[:3]:
                    day_name = nice_day(s["date"])
                    st.markdown(f":material/event_busy: **{escape(s.get('task_title') or 'Study')}** "
                                f"({day_name.lower() if day_name in ('Today', 'Tomorrow') else day_name}, {s['start_time']}) now clashes with {escape(s['clashes_with'])}.")
                if len(clashes) > 3:
                    st.caption(f"And {len(clashes) - 3} more.")
                if st.button("Replan my week", type="primary"):
                    planning.replan_week()
                    st.rerun()
    _setup_steps(plan)

    left, right = st.columns([3, 2], gap="large")
    with left:
        _timeline(day, plan)
    with right:
        _deadlines()
