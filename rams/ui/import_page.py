"""Import a timetable, syllabus or calendar: read it, let the student correct it, then save."""
from __future__ import annotations

from typing import Any, Dict, List

import streamlit as st

from rams.ai.document_reader import read
from rams.services import importer
from rams.services.settings import get_settings
from rams.ui.common import PRIORITIES, as_date, header, notify, page_link
from rams.ui.settings import PROVIDERS, api_key, model_for

FILES = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}


def _reader(needs_eyes: bool):
    """(provider, key, model). Gemini reads documents best, and is the only one that reads pictures."""
    settings = get_settings()
    provider = settings["provider"]
    if provider != "gemini" and (needs_eyes or api_key("gemini")):
        return "gemini", api_key("gemini"), None
    return provider, api_key(provider), model_for(settings)


def _read(upload, text: str) -> None:
    extension = upload.name.rsplit(".", 1)[-1].lower() if upload else ""
    try:
        if extension == "ics":
            found = importer.parse_ics(upload.getvalue().decode("utf-8", errors="replace"))
        else:
            scan = extension in FILES
            provider, key, model = _reader(scan)
            if not key:
                st.error(f"Reading {'pictures and PDFs' if scan else 'text'} needs a {PROVIDERS[provider][0]} API key. Calendar files (.ics) work without one.")
                return
            if upload and not scan:
                text = upload.getvalue().decode("utf-8", errors="replace")
            with st.spinner("Reading. This can take half a minute."):
                found = read(text=text[:60_000], data=upload.getvalue() if scan else None, mime=FILES.get(extension, ""),
                             provider=provider, model=model, api_key=key)
    except Exception as exc:
        st.error(str(exc))
        return
    if not any(found.values()):
        st.warning("No upcoming classes, events or deadlines were found in that.")
        return
    st.session_state["import_found"] = found
    st.rerun()


def _start() -> None:
    with st.form("import"):
        upload = st.file_uploader("Choose a file", type=["ics", "pdf", "png", "jpg", "jpeg", "webp", "txt", "csv"],
                                  help="A photo of your timetable, a syllabus PDF, or a calendar file from Google Calendar, Moodle or Canvas.")
        text = st.text_area("Or paste text", height=160, placeholder="Mon & Wed 9:00-10:30 Physics\nAssignment 2 due 14 January")
        go = st.form_submit_button("Read it", type="primary", icon=":material/document_scanner:")
    st.caption("Calendar files are read on this computer. Anything else is sent to Google Gemini, or to NVIDIA if you have no Gemini key. Nothing is saved until you approve it.")
    if go:
        if upload or text.strip():
            _read(upload, text)
        else:
            st.error("Choose a file or paste some text first.")


def _table(title: str, rows: List[Dict[str, Any]], key: str, columns: Dict[str, Any]) -> List[Dict[str, Any]]:
    if not rows:
        return []
    st.subheader(title)
    edited = st.data_editor([{"add": True, **r} for r in rows], key=key, hide_index=True, width="stretch",
                            column_order=["add", *columns], column_config={"add": st.column_config.CheckboxColumn("Add", width="small"), **columns})
    return [{k: v for k, v in r.items() if k != "add"} for r in edited if r["add"]]


def _review(found: Dict[str, List[Dict[str, Any]]]) -> None:
    st.write("Check this against the original. You can edit any cell, or untick what you don't want.")
    text, col = st.column_config.TextColumn, st.column_config
    classes = [{**c, "days": ", ".join(d[:3].title() for d in c["days"])} for c in found["classes"]]
    events = [{**e, "date": as_date(e["date"])} for e in found["events"]]
    work = [{**t, "due_date": as_date(t["due_date"])} for t in found["tasks"]]
    chosen = {
        "classes": _table("Every week", classes, "import_classes", {"name": text("Class", required=True), "days": text("Days", required=True), "start_time": text("From"), "end_time": text("To")}),
        "events": _table("Once", events, "import_events", {"name": text("Event", required=True), "date": col.DateColumn("Day", format="DD/MM/YYYY"), "start_time": text("From"), "end_time": text("To")}),
        "tasks": _table("To do", work, "import_tasks", {"title": text("Task", required=True), "due_date": col.DateColumn("Due", format="DD/MM/YYYY"),
                                                          "hours": col.NumberColumn("Hours", min_value=0.25, max_value=100.0, step=0.25, help="A guess. Correct it if you know better."),
                                                          "priority": col.SelectboxColumn("Priority", options=PRIORITIES)}),
    }
    count = sum(map(len, chosen.values()))
    with st.container(horizontal=True):
        save = st.button(f"Add {count} to RAMS", type="primary", disabled=not count)
        if st.button("Start over"):
            del st.session_state["import_found"]
            st.rerun()
    if save:
        result = importer.save(chosen)
        del st.session_state["import_found"]
        st.session_state["import_problems"] = result["problems"]
        parts = [f"{result[k]} {name if result[k] != 1 else name[:-1] if name != 'classes' else 'class'}" for k, name in
                 (("classes", "classes"), ("events", "events"), ("tasks", "tasks")) if result[k]]
        already = f" {result['already_there']} were already there." if result["already_there"] else ""
        notify(f"Added {', '.join(parts) or 'nothing new'}.{already}")


def render() -> None:
    header("Import", "Fill your routine and task list from a timetable, syllabus or calendar.")
    for problem in st.session_state.pop("import_problems", []):
        st.warning(problem)
    if "import_found" in st.session_state:
        _review(st.session_state["import_found"])
    else:
        _start()
        page_link("week", "Make a plan from what you have", "calendar_view_week")
