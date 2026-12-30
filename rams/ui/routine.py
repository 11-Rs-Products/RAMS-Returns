"""Weekly routine and one-off commitments: the time RAMS must plan around."""
from __future__ import annotations

from datetime import date, time, timedelta
from typing import Any, Dict

import streamlit as st

from rams.services import availability, calendar_sync
from rams.timeutil import today_local
from rams.ui.common import as_time, attempt, busy_items, clock, confirm, escape, header, nice_day, page_link, week_grid

DAYS = availability.ORDERED_WEEKDAYS
CATEGORIES = ["class", "study", "gym", "sleep", "commute", "work", "personal", "other"]


def weekly_form() -> None:
    with st.form("routine_add", clear_on_submit=True, border=False):
        a, b = st.columns([3, 2])
        name = a.text_input("What", placeholder="Physics lecture")
        category = b.selectbox("Type", CATEGORIES, format_func=str.capitalize)
        days = st.pills("Days", DAYS, selection_mode="multi", format_func=lambda d: d[:3].title())
        a, b = st.columns(2)
        start, end = a.time_input("From", time(9)), b.time_input("To", time(10), help="For sleep, 23:00 to 07:00 works.")
        if st.form_submit_button("Add to my week", type="primary"):
            attempt(lambda: availability.create_recurring_schedule(name, list(days), clock(start), clock(end), category), "Added to your week.")


def _add_forms() -> None:
    weekly, once = st.tabs(["Every week", "Just once"])
    with weekly:
        weekly_form()
    with once.form("event_add", clear_on_submit=True, border=False):
        a, b = st.columns([3, 2])
        name = a.text_input("What", placeholder="Dentist")
        day = b.date_input("Day", today_local(), min_value=today_local(), format="DD/MM/YYYY")
        a, b = st.columns(2)
        start, end = a.time_input("From", time(10)), b.time_input("To", time(11))
        if st.form_submit_button("Add", type="primary"):
            attempt(lambda: availability.create_one_time_commitment(name, day.isoformat(), clock(start), clock(end)), "Added.")


@st.dialog("Edit")
def _edit_routine(r: Dict[str, Any]) -> None:
    with st.form("routine_edit", border=False):
        name = st.text_input("What", r["activity_name"])
        category = st.selectbox("Type", CATEGORIES, CATEGORIES.index(r["category"]) if r["category"] in CATEGORIES else 7, format_func=str.capitalize)
        days = st.pills("Days", DAYS, selection_mode="multi", default=r["days_list"], format_func=lambda d: d[:3].title())
        a, b = st.columns(2)
        start, end = a.time_input("From", as_time(r["start_time"])), b.time_input("To", as_time(r["end_time"]))
        if st.form_submit_button("Save", type="primary"):
            attempt(lambda: availability.update_recurring_schedule(r["id"], name, category, list(days), clock(start), clock(end)), "Saved.")


@st.dialog("Edit")
def _edit_event(c: Dict[str, Any]) -> None:
    with st.form("event_edit", border=False):
        name = st.text_input("What", c["activity_name"])
        day = st.date_input("Day", date.fromisoformat(c["date"]), format="DD/MM/YYYY")
        a, b = st.columns(2)
        start, end = a.time_input("From", as_time(c["start_time"])), b.time_input("To", as_time(c["end_time"]))
        if st.form_submit_button("Save", type="primary"):
            attempt(lambda: availability.update_one_time_commitment(
                c["id"], activity_name=name, date=day.isoformat(), start_time=clock(start), end_time=clock(end)), "Saved.")


def _row(text: str, key: str, edit, remove, name: str) -> None:
    label, buttons = st.columns([4, 2], vertical_alignment="center")
    label.markdown(text)
    with buttons.container(horizontal=True, horizontal_alignment="right"):
        if st.button("Edit", key=f"{key}_edit", type="tertiary"):
            edit()
        if st.button("Delete", key=f"{key}_del", type="tertiary"):
            confirm(f"Delete “{escape(name)}”?", remove, "Deleted.")


def render() -> None:
    header("Routine", "Classes, sleep, gym and appointments. RAMS plans around these, and fills hours of the type Study first.")
    recurring = availability.list_recurring_schedules()
    events = availability.list_one_time_commitments(date_from=today_local().isoformat(), treat_as=("busy", "study"))
    if recurring:
        week_grid(busy_items(recurring, []))
    page_link("import", "Import a timetable or calendar", "upload_file")
    with st.expander("Add something", expanded=not recurring, icon=":material/add:"):
        _add_forms()

    left, right = st.columns(2, gap="large")
    with left:
        st.subheader("Every week")
        if not recurring:
            st.write("Start with your class timetable and the hours you sleep.")
        for r in recurring:
            days = "Every day" if len(r["days_list"]) == 7 else "Weekdays" if r["days_list"] == DAYS[:5] else ", ".join(d[:3].title() for d in r["days_list"])
            _row(f"**{escape(r['activity_name'])}**  \n:gray[:small[{days} · {r['start_time']}–{r['end_time']}]]", f"r{r['id']}", lambda r=r: _edit_routine(r),
                 lambda r=r: availability.delete_recurring_schedule(r["id"], confirmed=True), r["activity_name"])
    with right:
        st.subheader("Coming up")
        if not events:
            st.write("No one-off commitments.")
        if calendar_sync.links():
            page_link("settings", "Choose which calendar events count", "sync")
        else:
            page_link("settings", "Connect Google Calendar", "add_link")
        soon = (today_local() + timedelta(days=14)).isoformat()
        later = [c for c in events if c["source"] == "calendar" and c["date"] > soon]
        for c in events:
            if c in later:
                continue
            if c["source"] == "calendar":
                st.markdown(f"**{escape(c['activity_name'])}**  \n:gray[:small[{nice_day(c['date'])} · {c['start_time']}–{c['end_time']} · {'study time' if c['treat_as'] == 'study' else 'from your calendar'}]]")
                continue
            _row(f"**{escape(c['activity_name'])}**  \n:gray[:small[{nice_day(c['date'])} · {c['start_time']}–{c['end_time']}]]", f"c{c['id']}", lambda c=c: _edit_event(c),
                 lambda c=c: availability.delete_one_time_commitment(c["id"], confirmed=True), c["activity_name"])
        if later:
            st.caption(f"And {len(later)} more from your calendar after the next two weeks.")
