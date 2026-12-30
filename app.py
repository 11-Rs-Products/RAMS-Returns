"""RAMS entry point. Run with: python3 -m streamlit run app.py"""
import logging
from pathlib import Path

import streamlit as st

from rams.db import init_db
from rams.services import background, calendar_sync
from rams.ui import about, chat, common, drafts, import_page, opportunities, routine, settings, signin, tasks, team, today, week, welcome

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

st.set_page_config(page_title="RAMS", page_icon=":material/event_available:", layout="wide")

PAGES = {
    "": [
        ("today", today, "Today", "today"),
        ("chat", chat, "Chat", "chat"),
    ],
    "Plan": [
        ("tasks", tasks, "Tasks", "checklist"),
        ("week", week, "Week plan", "calendar_view_week"),
        ("routine", routine, "Routine", "repeat"),
        ("import", import_page, "Import", "upload_file"),
    ],
    "Grow": [
        ("opportunities", opportunities, "Opportunities", "emoji_events"),
        ("drafts", drafts, "Drafts", "edit_note"),
        ("team", team, "Team", "group"),
    ],
    "RAMS": [
        ("about", about, "About me", "person"),
        ("settings", settings, "Settings", "settings"),
    ],
}

signin.require([name for entries in PAGES.values() for name, *_ in entries])
if "database_ready" not in st.session_state:
    init_db()
    background.start()
    calendar_sync.start()
    st.session_state["database_ready"] = True

menu, registry = {}, {}
for section, entries in PAGES.items():
    menu[section] = []
    for name, module, title, icon in entries:
        page = st.Page(module.render, title=title, icon=f":material/{icon}:", url_path=name, default=name == "today")
        menu[section].append(page)
        registry[name] = page

current = st.navigation(menu)
st.logo(str(Path(__file__).with_name("rams") / "ui" / "logo.svg"), size="large")
st.html(common.PAGE_CSS)
common.register_pages(registry)
signin.sidebar()
common.show_notices()
settings.answer_from_google()
if current is not registry["today"]:
    welcome.resume_link()
current.run()
