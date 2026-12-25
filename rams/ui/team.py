"""Hackathon teams: who does what, who is overloaded, and when everyone is free."""
from __future__ import annotations

from datetime import time
from typing import Any, Dict

import streamlit as st

from rams.services import teams
from rams.services.availability import ORDERED_WEEKDAYS
from rams.ui.common import attempt, clock, confirm, duration, escape, header, nice_day, notify


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


@st.dialog("New team")
def _new_team() -> None:
    with st.form("team_new", border=False):
        name = st.text_input("Team name")
        if st.form_submit_button("Create", type="primary"):
            attempt(lambda: teams.create_team(name), "Team created.")


def _tasks(team_id: int, view: Dict[str, Any], members: Dict[int, str]) -> None:
    titles = {t["id"]: t["title"] for t in view["tasks"]}
    with st.form("team_task", clear_on_submit=True):
        a, b, c = st.columns([4, 1.4, 2], vertical_alignment="bottom")
        title = a.text_input("Add a task", placeholder="Record the demo video")
        hours = b.number_input("Hours", 0.5, 200.0, 1.0, 0.5)
        due = c.date_input("Due", value=None, format="DD/MM/YYYY")
        a, b, c = st.columns([2.7, 2.7, 2], vertical_alignment="bottom")
        owner = a.selectbox("Owner", [None, *members], format_func=lambda i: members.get(i, "Nobody yet"))
        after = b.selectbox("Can start after", [None, *titles], format_func=lambda i: titles.get(i, "Any time"))
        if c.form_submit_button("Add", type="primary", width="stretch"):
            attempt(lambda: teams.add_task(team_id, title, int(hours * 60), due.isoformat() if due else None, owner, after), "Task added.")

    for t in sorted(view["tasks"], key=lambda t: (t["status"] == "completed", t["due_date"] or "9999")):
        done = t["status"] == "completed"
        tick, text, own, more = st.columns([0.4, 4, 2, 0.9], vertical_alignment="center")
        if tick.checkbox("Done", done, key=f"tt_{t['id']}_{t['status']}", label_visibility="collapsed") != done:
            teams.update_task(t["id"], status="pending" if done else "completed")
            st.rerun()
        facts = [duration(t["estimated_minutes"]), f"due {nice_day(t['due_date'])}" if t["due_date"] else "", f"after {escape(t['depends_on'])}" if t["depends_on"] else ""]
        name = escape(t["title"])
        text.markdown((f":gray[~~{name}~~]" if done else f"**{name}**") + f"  \n:gray[:small[{' · '.join(f for f in facts if f)}]]")
        options = [None, *members]
        new = own.selectbox("Owner", options, options.index(t["owner_id"]), format_func=lambda i: members.get(i, "Nobody yet"),
                            key=f"to_{t['id']}_{t['owner_id']}", label_visibility="collapsed")
        if new != t["owner_id"]:
            teams.update_task(t["id"], owner_id=new)
            st.rerun()
        if more.button("Delete", key=f"td_{t['id']}", type="tertiary"):
            confirm(f"Delete “{name}”?", lambda t=t: teams.delete_task(t["id"]), "Task deleted.")

    if members and any(not t["owner_id"] and t["status"] != "completed" for t in view["tasks"]):
        if st.button("Suggest owners", icon=":material/auto_awesome:"):
            _suggest(team_id, members)


@st.dialog("Suggested owners")
def _suggest(team_id: int, members: Dict[int, str]) -> None:
    proposal = teams.suggest_owners(team_id)
    for p in proposal:
        st.markdown(f"**{escape(p['title'])}** → {escape(p['owner'] or 'nobody')}  \n:gray[:small[{escape(p['reason'])}]]")
    if st.button("Assign these", type="primary"):
        for p in proposal:
            if p["owner_id"] in members:
                teams.update_task(p["task_id"], owner_id=p["owner_id"])
        notify("Owners assigned.")


def _members(team_id: int, view: Dict[str, Any]) -> None:
    for m in view["members"]:
        with st.container(border=True):
            text, buttons = st.columns([4, 2], vertical_alignment="center")
            about = " · ".join(escape(x) for x in (m["role"], m["skills"]) if x)
            text.markdown(f"**{escape(m['name'])}**{' (you)' if m['is_self'] else ''}" + (f"  \n:gray[:small[{about}]]" if about else ""))
            with buttons.container(horizontal=True, horizontal_alignment="right"):
                if not m["is_self"] and st.button("Free time", key=f"mf_{m['id']}"):
                    _free_time(m)
                if st.button("Remove", key=f"mr_{m['id']}", type="tertiary"):
                    confirm(f"Remove {escape(m['name'])}? Their tasks will have no owner.", lambda m=m: teams.remove_member(m["id"]), "Member removed.", "Remove")
            limit = m["weekly_hours"] * 60
            st.progress(min(1.0, m["week_minutes"] / limit) if limit else float(bool(m["week_minutes"])),
                        text=f"{duration(m['week_minutes'])} of {m['weekly_hours']:g}h this week")
            free = "; ".join(f"{d[:3].title()} " + ", ".join(f"{_hhmm(s)}–{_hhmm(e)}" for s, e in w) for d, w in m["free"].items())
            st.caption(f"Free: {free}" if free else "Add your classes under Routine so RAMS knows when you are free." if m["is_self"] else "Free time not entered yet.")
    with st.expander("Add a member", expanded=not view["members"], icon=":material/person_add:"):
        with st.form("team_member", clear_on_submit=True, border=False):
            a, b = st.columns(2)
            name, role = a.text_input("Name"), b.text_input("Role", placeholder="Frontend")
            skills = a.text_input("Skills", placeholder="python, design")
            weekly = b.number_input("Hours they can give each week", 0.0, 80.0, 10.0, 1.0)
            me = st.checkbox("This is me", help="Your free time then comes from your own routine.")
            if st.form_submit_button("Add", type="primary"):
                attempt(lambda: teams.add_member(team_id, name, role, skills, weekly, me), "Member added.")


@st.dialog("Free time")
def _free_time(m: Dict[str, Any]) -> None:
    st.markdown(f"When is **{escape(m['name'])}** free?")
    with st.form("team_free", border=False):
        days = st.pills("Days", ORDERED_WEEKDAYS, selection_mode="multi", format_func=lambda d: d[:3].title())
        a, b = st.columns(2)
        start, end = a.time_input("From", time(18)), b.time_input("To", time(21))
        if st.form_submit_button("Add", type="primary"):
            attempt(lambda: teams.add_availability(m["id"], ",".join(days), clock(start), clock(end)), "Free time added.")
    if m["free"] and st.button("Clear everything entered", type="tertiary"):
        teams.clear_availability(m["id"])
        notify("Free time cleared.")


def _meetings(team_id: int, members: Dict[int, str]) -> None:
    if len(members) < 2:
        st.write("Add at least two members to find a time that works.")
        return
    a, b = st.columns(2)
    length = a.select_slider("Meeting length", [15, 30, 45, 60, 90, 120, 180, 240], 60, format_func=duration)
    need = b.number_input("People who must be there", 2, len(members), len(members), key=f"need_{team_id}_{len(members)}")
    found = teams.shared_windows(team_id, length, need)
    if found["missing_availability"]:
        st.caption(f"Free time unknown for {', '.join(escape(n) for n in found['missing_availability'])}, so they are not counted.")
    if not found["windows"]:
        st.write("No time works. Try a shorter meeting or fewer people.")
    for w in found["windows"]:
        st.markdown(f"**{w['day'].title()} {w['start_time']}–{w['end_time']}** :gray[{escape(', '.join(w['members']))}]")


def render() -> None:
    header("Team", "Share out hackathon work and find times to meet. Only you see this; enter teammates' details yourself.")
    every = {t["id"]: t["name"] for t in teams.list_teams()}
    if not every:
        st.write("Start a team for your next hackathon or group project.")
        if st.button("Create a team", type="primary"):
            _new_team()
        return
    with st.container(horizontal=True, vertical_alignment="bottom"):
        team_id = st.selectbox("Team", list(every), format_func=every.get, key="team_pick")
        if st.button("New team"):
            _new_team()
        if st.button("Delete team", type="tertiary"):
            confirm(f"Delete “{escape(every[team_id])}” with all its members and tasks?", lambda: teams.delete_team(team_id), "Team deleted.")
    view = teams.team_overview(team_id)
    members = {m["id"]: m["name"] for m in view["members"]}
    if view["issues"]:
        st.warning("\n".join(f"- {escape(i)}" for i in view["issues"]), icon=":material/warning:")
    tasks, people, meetings = st.tabs(["Tasks", "Members", "Meeting times"])
    with tasks:
        _tasks(team_id, view, members)
    with people:
        _members(team_id, view)
    with meetings:
        _meetings(team_id, members)
