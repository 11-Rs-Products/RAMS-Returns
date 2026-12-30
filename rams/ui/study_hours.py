"""The form that asks when and how much a student studies. Used in the first-time setup and on the Week plan."""
from __future__ import annotations

import streamlit as st

from rams.services import habits
from rams.services.availability import ORDERED_WEEKDAYS
from rams.ui.common import as_time, attempt, clock

SESSIONS = [25, 45, 60, 90, 120]


def form(button: str, done: str, then=lambda: None) -> None:
    now = habits.suggested()
    with st.form("study_hours", border=False):
        a, b = st.columns(2)
        start = a.time_input("I can study from", as_time(now["study_start"]), step=1800)
        end = b.time_input("Until", as_time(now["study_end"]), step=1800, help="Past midnight is fine, such as 18:00 until 02:00.")
        hours = st.slider("Most study in one day (hours)", 0.5, 12.0, min(12.0, float(now["study_hours"])), 0.5,
                          help="A limit, not a goal. RAMS plans less when there is less to do.")
        lengths = sorted({*SESSIONS, now["session_minutes"]})
        length = st.segmented_control("Longest session (minutes)", lengths, default=now["session_minutes"])
        rest = st.slider("Break between sessions (minutes)", 0, 60, min(60, now["break_minutes"]), 5)
        off = st.pills("Days off", ORDERED_WEEKDAYS, selection_mode="multi", default=now["days_off"], format_func=lambda d: d[:3].title())
        if st.form_submit_button(button, type="primary"):
            def save() -> None:
                habits.save_habits({"study_start": clock(start), "study_end": clock(end), "study_hours": hours, "break_minutes": rest,
                                    "session_minutes": length or now["session_minutes"], "days_off": list(off)})
                then()
            attempt(save, done)


@st.dialog("How you study")
def dialog(has_plan: bool) -> None:
    form("Save", "Saved. Replan to use it." if has_plan else "Saved.")
