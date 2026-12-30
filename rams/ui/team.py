"""Hackathon teams: who does what, who is overloaded, and when everyone is free."""
from __future__ import annotations

from datetime import time
from typing import Any, Callable, Dict

import streamlit as st

from rams import accounts
from rams.services import shared_teams, teams
from rams.services.availability import ORDERED_WEEKDAYS
from rams.ui.common import attempt, clock, confirm, duration, escape, header, nice_day, notify


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _change(action: Callable[[], Any]) -> None:
    try:
        action()
    except ValueError as exc:  # a teammate removed it a moment ago
        notify(str(exc), ok=False)
    st.rerun()


@st.dialog("New team")
def _new_team() -> None:
    with st.form("team_new", border=False):
        name = st.text_input("Team name")
        if st.form_submit_button("Create", type="primary"):
            attempt(lambda: teams.create_team(name), "Team created.")


def _tasks(team_id: int, place: Any, view: Dict[str, Any], members: Dict[int, str]) -> None:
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
            attempt(lambda: teams.add_task(team_id, title, int(hours * 60), due.isoformat() if due else None, owner, after, place), "Task added.")

    for t in sorted(view["tasks"], key=lambda t: (t["status"] == "completed", t["due_date"] or "9999")):
        done = t["status"] == "completed"
        tick, text, own, more = st.columns([0.4, 4, 2, 0.9], vertical_alignment="center")
        if tick.checkbox("Done", done, key=f"tt_{t['id']}_{t['status']}", label_visibility="collapsed") != done:
            _change(lambda: teams.update_task(t["id"], place, status="pending" if done else "completed"))
        facts = [duration(t["estimated_minutes"]), f"due {nice_day(t['due_date'])}" if t["due_date"] else "", f"after {escape(t['depends_on'])}" if t["depends_on"] else ""]
        name = escape(t["title"])
        text.markdown((f":gray[~~{name}~~]" if done else f"**{name}**") + f"  \n:gray[:small[{' · '.join(f for f in facts if f)}]]")
        options = [None, *members]
        new = own.selectbox("Owner", options, options.index(t["owner_id"]), format_func=lambda i: members.get(i, "Nobody yet"),
                            key=f"to_{t['id']}_{t['owner_id']}", label_visibility="collapsed")
        if new != t["owner_id"]:
            _change(lambda: teams.update_task(t["id"], place, owner_id=new))
        if more.button("Delete", key=f"td_{t['id']}", type="tertiary"):
            confirm(f"Delete “{name}”?", lambda t=t: teams.delete_task(t["id"], place), "Task deleted.")

    if members and any(not t["owner_id"] and t["status"] != "completed" for t in view["tasks"]):
        if st.button("Suggest owners", icon=":material/auto_awesome:"):
            _suggest(team_id, place, members)


@st.dialog("Suggested owners")
def _suggest(team_id: int, place: Any, members: Dict[int, str]) -> None:
    proposal = teams.suggest_owners(team_id, place)
    for p in proposal:
        st.markdown(f"**{escape(p['title'])}** → {escape(p['owner'] or 'nobody')}  \n:gray[:small[{escape(p['reason'])}]]")
    if st.button("Assign these", type="primary"):
        def assign() -> None:
            for p in proposal:
                if p["owner_id"] in members:
                    teams.update_task(p["task_id"], place, owner_id=p["owner_id"])
        attempt(assign, "Owners assigned.")


def _members(number: int, team_id: int, place: Any, view: Dict[str, Any], shared: bool) -> None:
    for m in view["members"]:
        with st.container(border=True):
            text, buttons = st.columns([4, 2], vertical_alignment="center")
            about = " · ".join(escape(x) for x in (m["role"], m["skills"]) if x)
            text.markdown(f"**{escape(m['name'])}**{' (you)' if m['is_self'] else ''}{' :gray-badge[Not joined yet]' if shared and not m['joined'] else ''}" + (f"  \n:gray[:small[{about}]]" if about else ""))
            with buttons.container(horizontal=True, horizontal_alignment="right"):
                if not m["is_self"] and not m["joined"] and st.button("Free time", key=f"mf_{m['id']}"):
                    _free_time(m, place)
                if shared and m["is_self"] and st.button("Edit", key=f"me_{m['id']}"):
                    _edit_me(number, m)
                if not (shared and (m["is_self"] or m["joined"] and not shared_teams.is_owner(number))) and st.button("Remove", key=f"mr_{m['id']}", type="tertiary"):
                    confirm(f"Remove {escape(m['name'])}? Their tasks will have no owner.",
                            lambda m=m: shared_teams.remove_member(number, m["id"]) if shared else teams.remove_member(m["id"]), "Member removed.", "Remove")
            limit = m["weekly_hours"] * 60
            st.progress(min(1.0, m["week_minutes"] / limit) if limit else float(bool(m["week_minutes"])),
                        text=f"{duration(m['week_minutes'])} of {m['weekly_hours']:g}h this week")
            free = "; ".join(f"{d[:3].title()} " + ", ".join(f"{_hhmm(s)}–{_hhmm(e)}" for s, e in w) for d, w in m["free"].items())
            st.caption(f"Free: {free}" if free else "Add your classes under Routine so RAMS knows when you are free." if m["is_self"] else
                       f"{escape(m['name'])} has not added a routine yet." if m["joined"] else "Free time not entered yet.")
    with st.expander("Add someone who has no account" if shared else "Add a member", expanded=not view["members"], icon=":material/person_add:"):
        with st.form("team_member", clear_on_submit=True, border=False):
            a, b = st.columns(2)
            name, role = a.text_input("Name"), b.text_input("Role", placeholder="Frontend")
            skills = a.text_input("Skills", placeholder="python, design")
            weekly = b.number_input("Hours they can give each week", 0.0, 80.0, 10.0, 1.0)
            me = not shared and st.checkbox("This is me", help="Your free time then comes from your own routine.")
            if st.form_submit_button("Add", type="primary"):
                attempt(lambda: teams.add_member(team_id, name, role, skills, weekly, me, place), "Member added.")


@st.dialog("Free time")
def _free_time(m: Dict[str, Any], place: Any) -> None:
    st.markdown(f"When is **{escape(m['name'])}** free?")
    with st.form("team_free", border=False):
        days = st.pills("Days", ORDERED_WEEKDAYS, selection_mode="multi", format_func=lambda d: d[:3].title())
        a, b = st.columns(2)
        start, end = a.time_input("From", time(18)), b.time_input("To", time(21))
        if st.form_submit_button("Add", type="primary"):
            attempt(lambda: teams.add_availability(m["id"], ",".join(days), clock(start), clock(end), place), "Free time added.")
    if m["free"] and st.button("Clear everything entered", type="tertiary"):
        teams.clear_availability(m["id"], place)
        notify("Free time cleared.")


def _meetings(team_id: int, place: Any, members: Dict[int, str]) -> None:
    if len(members) < 2:
        st.write("Add at least two members to find a time that works.")
        return
    a, b = st.columns(2)
    length = a.select_slider("Meeting length", [15, 30, 45, 60, 90, 120, 180, 240], 60, format_func=duration)
    need = b.number_input("People who must be there", 2, len(members), len(members), key=f"need_{team_id}_{len(members)}")
    found = teams.shared_windows(team_id, length, need, place)
    if found["missing_availability"]:
        st.caption(f"Free time unknown for {', '.join(escape(n) for n in found['missing_availability'])}, so they are not counted.")
    if not found["windows"]:
        st.write("No time works. Try a shorter meeting or fewer people.")
    for w in found["windows"]:
        st.markdown(f"**{w['day'].title()} {w['start_time']}–{w['end_time']}** :gray[{escape(', '.join(w['members']))}]")


@st.dialog("About you in this team")
def _edit_me(number: int, m: Dict[str, Any]) -> None:
    with st.form("team_me", border=False):
        role = st.text_input("Role", m["role"] or "", placeholder="Frontend")
        skills = st.text_input("Skills", m["skills"] or "", placeholder="python, design")
        weekly = st.number_input("Hours you can give each week", 0.0, 80.0, float(m["weekly_hours"]), 1.0)
        if st.form_submit_button("Save", type="primary"):
            attempt(lambda: shared_teams.update_me(number, role, skills, weekly), "Saved.")


SEEN = "Teammates see your name, role, skills, team tasks and the hours you are free. They don't see what fills your other hours, or anything else in RAMS."


@st.dialog("Invite teammates")
def _invite(number: int, shared: bool, view: Dict[str, Any]) -> None:
    if not shared:
        st.write("Everyone who joins sees and changes the same tasks, and RAMS keeps their free time up to date from their own routine.")
        st.caption(SEEN)
        listed = any(m["is_self"] for m in view["members"])
        with st.form("team_share", border=False):
            name = "" if listed else st.text_input("Your name in this team")
            if st.form_submit_button("Share this team", type="primary"):
                def share() -> None:
                    st.session_state["team_next"] = shared_teams.share(number, name)
                attempt(share, "Team shared. Now invite your teammates.")
        return
    st.write("Send this code to your teammates. In their own RAMS they open **Team**, choose **Join a team** and paste it.")
    st.code(shared_teams.invite(number), language=None)
    st.caption(f"Anyone with the code can join. It works for up to {shared_teams.INVITE_DAYS} days.")
    if st.button("Stop this code", type="tertiary"):
        shared_teams.cancel_invite(number)
        notify("The code no longer works.")


@st.dialog("Join a team")
def _join() -> None:
    code = st.text_input("Code from your teammate", placeholder="ABCD-EFGH-JKMN-PQRS-TUVW")
    if not code.strip():
        return
    try:
        team = shared_teams.look_inside(code)
    except ValueError as exc:
        st.error(str(exc))
        return
    st.markdown(f"### {escape(team['name'])}")
    st.caption(SEEN)
    with st.form("team_join", border=False):
        who, name = None, ""
        if not team["already_in"]:
            if team["waiting"]:
                who = st.selectbox("Who are you?", [None, *team["waiting"]], format_func=lambda i: team["waiting"].get(i, "I'm not on the list"))
            name = st.text_input("Your name" + (", if you are not on the list" if team["waiting"] else ""))
        if st.form_submit_button("Join", type="primary"):
            def join() -> None:
                st.session_state["team_next"] = shared_teams.join(code, name, who)
            attempt(join, f"You are in {escape(team['name'])}.")


def render() -> None:
    website = accounts.is_website()
    header("Team", "Share out hackathon work and find times to meet." if website else "Share out hackathon work and find times to meet. Only you see this; enter teammates' details yourself.")
    every = {t["id"]: t for t in shared_teams.everything()}
    chosen = st.session_state.pop("team_next", None)
    if chosen in every:
        st.session_state["team_pick"] = chosen
    elif st.session_state.get("team_pick") not in every:
        st.session_state.pop("team_pick", None)  # deleted, or no longer a member
    if not every:
        st.write("Start a team for your next hackathon or group project" + (", or join one with a teammate's code." if website else "."))
        with st.container(horizontal=True):
            if st.button("Create a team", type="primary"):
                _new_team()
            if website and st.button("Join a team"):
                _join()
        return
    with st.container(horizontal=True, vertical_alignment="bottom"):
        number = st.selectbox("Team", list(every), format_func=lambda i: every[i]["name"], key="team_pick")
        if st.button("New team"):
            _new_team()
        if website and st.button("Join a team"):
            _join()
    shared, name = every[number]["shared"], escape(every[number]["name"])
    team_id, place = shared_teams.locate(number)
    view = teams.team_overview(team_id, place)
    members = {m["id"]: m["name"] for m in view["members"]}
    with st.container(horizontal=True, vertical_alignment="center"):
        if shared:
            joined = sum(m["joined"] for m in view["members"])
            st.markdown(f":green[:material/group:] Shared with {joined - 1} teammate{'s' if joined != 2 else ''}" if joined > 1 else ":gray[:material/group:] No one has joined yet")
        if website and st.button("Invite teammates", icon=":material/person_add:", type="primary" if not shared else "secondary"):
            _invite(number, shared, view)
        if shared and st.button("Refresh", icon=":material/refresh:", type="tertiary"):
            st.rerun()
        if shared and st.button("Leave", type="tertiary"):
            alone = sum(m["joined"] for m in view["members"]) == 1
            confirm(f"Leave “{name}”? " + ("No one else has joined, so the team and its tasks are deleted." if alone else "Your tasks stay with the team and will have no owner."),
                    lambda: shared_teams.leave(number), "You left the team.", "Leave")
        if (not shared or shared_teams.is_owner(number)) and st.button("Delete team", type="tertiary"):
            confirm(f"Delete “{name}” with all its members and tasks" + (", for everyone in it?" if shared else "?"),
                    lambda: shared_teams.delete(number) if shared else teams.delete_team(number), "Team deleted.")
    if view["issues"]:
        st.warning("\n".join(f"- {escape(i)}" for i in view["issues"]), icon=":material/warning:")
    tasks, people, meetings = st.tabs(["Tasks", "Members", "Meeting times"])
    with tasks:
        _tasks(team_id, place, view, members)
    with people:
        _members(number, team_id, place, view, shared)
    with meetings:
        _meetings(team_id, place, members)
