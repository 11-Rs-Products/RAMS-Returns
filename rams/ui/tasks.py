"""The task list: add in one line, tick to finish, edit in a dialog."""
from __future__ import annotations

from typing import Any, Dict, List

import streamlit as st

from rams.services.pace import get_pace
from rams.services.settings import get_settings, save_settings
from rams.services.tasks import analyze_task_deadlines, create_task, delete_task, list_tasks, update_task
from rams.ui.common import PRIORITIES, PRIORITY_COLORS, as_date, ask_time_taken, attempt, duration, escape, finish_task, header, nice_day, notify, row

STATUS_NAMES = {"pending": "Not started", "in_progress": "In progress", "completed": "Done"}


def _add_form() -> None:
    with st.form("task_add", clear_on_submit=True):
        title, due, hours, priority, submit = st.columns([4, 2, 1.4, 1.6, 1.1], vertical_alignment="bottom")
        name = title.text_input("Add a task", placeholder="Linear algebra problem set")
        when = due.date_input("Due", value=None, format="DD/MM/YYYY")
        effort = hours.number_input("Hours", 0.25, 100.0, 1.0, 0.25, help="A rough guess is fine. RAMS uses it to find room in your week.")
        level = priority.selectbox("Priority", PRIORITIES, index=1, format_func=str.capitalize)
        if submit.form_submit_button("Add", type="primary", width="stretch"):
            try:
                created = create_task(name, due_at=when.isoformat() if when else None, priority=level, estimated_minutes=int(effort * 60))
            except ValueError as exc:
                st.error(str(exc))
            else:
                notify("You already have this task." if created.get("is_duplicate") else "Task added.")


@st.dialog("Edit task")
def _edit(task: Dict[str, Any]) -> None:
    with st.form("task_edit", border=False):
        title = st.text_input("Task", task["title"])
        a, b = st.columns(2)
        due = a.date_input("Due", as_date(task["due_at"]), format="DD/MM/YYYY")
        hours = b.number_input("Hours", 0.25, 1000.0, max(0.25, (task["estimated_minutes"] or 60) / 60), 0.25)
        priority = a.selectbox("Priority", PRIORITIES, PRIORITIES.index(task["priority"]), format_func=str.capitalize)
        status = b.selectbox("Status", list(STATUS_NAMES), list(STATUS_NAMES).index(task["status"]), format_func=STATUS_NAMES.get)
        notes = st.text_area("Notes", task["description"] or "")
        if st.form_submit_button("Save", type="primary"):
            unchanged = due == as_date(task["due_at"])  # keep an exact due time when the day was not edited
            attempt(lambda: update_task(
                task["id"], title=title, description=notes, priority=priority, status=status, estimated_minutes=round(hours * 60),
                due_at=due.isoformat() if due and not unchanged else None, clear_due_at=due is None) and None, "Task saved.")
    with st.popover("Delete this task", icon=":material/delete:"):
        st.write("This cannot be undone.")
        if st.button("Delete", type="primary", key="task_delete"):
            delete_task(task["id"], confirmed=True)
            notify("Task deleted.")


def _row(task: Dict[str, Any], overdue: bool = False) -> None:
    done = task["status"] == "completed"
    tick, text, edit = row(f"task-{task['id']}", [0.4, 7, 1])
    key = f"tick_{task['id']}_{task['status']}"
    if tick.checkbox("Done", value=done, key=key, label_visibility="collapsed") != done:
        if not done:
            finish_task(task, "Task finished.")
        update_task(task["id"], status="pending")
        notify("Task reopened.")
    title = escape(task["title"])
    details = [f":red[{nice_day(task['due_at'])}]" if overdue else nice_day(task["due_at"])] if task["due_at"] else []
    if task["estimated_minutes"]:
        details.append(duration(task["estimated_minutes"]))
    if not done and task["priority"] != "medium":
        details.append(f":{PRIORITY_COLORS[task['priority']]}[{task['priority'].capitalize()} priority]")
    if task["status"] == "in_progress":
        details.append("In progress")
    text.markdown((f":gray[~~{title}~~]" if done else f"**{title}**") + (f"  \n:gray[:small[{' · '.join(details)}]]" if details else ""))
    if edit.button("Edit", key=f"edit_{task['id']}", type="tertiary"):
        _edit(task)


def _pace() -> None:
    pace = get_pace()
    if not pace["known"] or 0.9 <= pace["factor"] <= 1.1:
        return
    using = get_settings()["use_pace"]
    text = f"Your last {pace['count']} tasks took about **{pace['factor']:g}×** as long as you guessed."
    if st.toggle(f"{text} Plan with my real pace", using, help="Week plans and time checks will use this instead of your raw estimates.") != using:
        save_settings({"use_pace": not using})
        notify("Replan your week to use this." if not using else "Plans will use your own estimates.")


def render() -> None:
    header("Tasks")
    ask_time_taken()
    _add_form()
    view, search = st.columns([2, 3], vertical_alignment="bottom")
    show = view.segmented_control("Show", ["To do", "Done"], default="To do", key="tasks_show", label_visibility="collapsed") or "To do"
    words = search.text_input("Search", placeholder="Search tasks", label_visibility="collapsed").strip().lower()

    def match(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [t for t in items if words in f"{t['title']} {t['description'] or ''}".lower()]

    if show == "Done":
        finished = match(sorted(list_tasks(status="completed", limit=200), key=lambda t: t["updated_at"], reverse=True))
        if not finished:
            st.write("No finished tasks match." if words else "Finished tasks will appear here.")
        for task in finished:
            _row(task)
        return

    d = analyze_task_deadlines()
    groups = [("Overdue", d["overdue"]), ("Due today", d["due_today"]), ("Next 7 days", d["due_this_week"]),
              ("Later", d["upcoming"]), ("No deadline", d["no_deadline"])]
    total = sum(len(items) for _, items in groups)
    if not total:
        st.write("Nothing to do. Add a task above, or tell RAMS about it in Chat.")
        return
    st.caption(f"{total} open, about {duration(d['total_remaining_minutes'])} of work")
    _pace()
    found = False
    for name, items in groups:
        items = sorted(match(items), key=lambda t: (t["due_at"] or "", PRIORITIES.index(t["priority"])))
        if items:
            found = True
            st.markdown(f"##### {name}")
            for task in items:
                _row(task, name == "Overdue")
    if not found:
        st.write("No tasks match your search.")
