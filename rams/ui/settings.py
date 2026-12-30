"""AI provider, chat behaviour, the student's data and the activity log."""
from __future__ import annotations

import os
from datetime import datetime, timezone

import streamlit as st

from rams.ai.chat import DEFAULT_MODEL, RECOMMENDED_MODELS, list_available_models
from rams.ai.nvidia import DEFAULT_NVIDIA_MODEL
from rams.ai.runtime import list_action_log
from rams.services import calendar_sync, reminders
from rams.services.data_export import erase_everything, export_json
from rams.services.settings import get_settings, save_settings
from rams.timeutil import get_configured_timezone, today_local
from rams.ui.common import confirm, escape, header, notify

PROVIDERS = {"gemini": ("Google Gemini", "GEMINI_API_KEY"), "nvidia": ("NVIDIA Nemotron", "NVIDIA_API_KEY")}


def api_key(provider: str) -> str:
    """A key typed this session, else the one in .env. Typed keys are never saved."""
    return st.session_state.get("typed_keys", {}).get(provider) or os.getenv(PROVIDERS[provider][1], "")


def model_for(settings) -> str:
    if settings["model"]:
        return settings["model"]
    return os.getenv("NVIDIA_MODEL", DEFAULT_NVIDIA_MODEL) if settings["provider"] == "nvidia" else DEFAULT_MODEL


def _ai() -> None:
    settings = get_settings()
    names = list(PROVIDERS)
    provider = st.radio("AI provider", names, names.index(settings["provider"]), format_func=lambda p: PROVIDERS[p][0], horizontal=True)
    if provider != settings["provider"]:
        save_settings({"provider": provider, "model": ""})
        st.rerun()

    variable = PROVIDERS[provider][1]
    if api_key(provider):
        st.markdown(":green[:material/check_circle:] API key found")
    else:
        st.warning(f"Chat needs an API key. Add `{variable}` to your `.env` file, or enter one below for this session.", icon=":material/key:")
    with st.expander("Use a different key for this session"):
        with st.form("typed_key", border=False, clear_on_submit=True):
            typed = st.text_input("API key", type="password", help="Kept in memory until you close RAMS, and never saved.")
            if st.form_submit_button("Use this key") and typed.strip():
                st.session_state.setdefault("typed_keys", {})[provider] = typed.strip()
                notify("Key set for this session.")

    current = model_for(settings)
    options = [os.getenv("NVIDIA_MODEL", DEFAULT_NVIDIA_MODEL)] if provider == "nvidia" else st.session_state.get("gemini_models", RECOMMENDED_MODELS)
    options = list(dict.fromkeys([current, *options]))
    chosen = st.selectbox("Model", options, 0, accept_new_options=True, help="Type a name to use one that is not listed.")
    if chosen and chosen != current:
        save_settings({"model": chosen})
        notify(f"Now using {chosen}.")
    if provider == "gemini" and api_key("gemini") and st.button("Load every available model", type="tertiary"):
        with st.spinner("Asking Gemini"):
            st.session_state["gemini_models"] = list_available_models(api_key("gemini"))
        st.rerun()

    st.subheader("Chat")
    labels = {
        "use_tools": ("Let RAMS act on my tasks and plans", "Deleting things always needs your click."),
        "use_memory": ("Use what RAMS knows about me", "Sends your profile, tasks and schedule to the AI provider with each message."),
        "learn_memories": ("Learn lasting facts from chats", "You can review them under About me."),
    }
    for key, (label, help_text) in labels.items():
        value = st.toggle(label, settings[key], help=help_text, key=f"set_{key}")
        if value != settings[key]:
            save_settings({key: value})
            st.rerun()


def _data() -> None:
    st.write("Everything is stored in one file on this computer. When you chat, your message and the context above it go to your AI provider.")
    st.download_button("Export everything", export_json(), file_name=f"rams-export-{today_local()}.json", mime="application/json",
                       icon=":material/download:")
    st.caption(f"Times use the {get_configured_timezone()} time zone. Change it with `RAMS_TIMEZONE` in `.env`.")
    st.subheader("Erase")
    if st.button("Erase all my data", icon=":material/delete_forever:"):
        _erase()


@st.dialog("Erase everything?")
def _erase() -> None:
    st.write("This permanently deletes your tasks, plans, routine, chats, teams, opportunities, drafts and settings, and disconnects your calendar. It cannot be undone, so export first if you might want them.")
    if st.text_input("Type ERASE to confirm") == "ERASE" and st.button("Erase everything", type="primary"):
        calendar_sync.disconnect()  # or the next sync would bring the events back
        erase_everything()
        for key in ("messages", "conversation_id"):
            st.session_state.pop(key, None)
        notify("All data erased.")


def _activity() -> None:
    st.caption("Everything RAMS did or tried to do from chat, newest first.")
    rows = list_action_log()
    if not rows:
        st.write("Nothing yet.")
        return
    results = {"success": "Done", "failed": "Failed", "awaiting_confirmation": "Waiting for you", "cancelled": "Cancelled"}
    zone = get_configured_timezone()

    def local(stamp: str) -> datetime:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None)
    st.dataframe([{"When": local(r["created_at"]), "Action": r["tool"].replace("_", " ").capitalize(), "Result": results.get(r["status"], r["status"]),
                   "You approved": bool(r["confirmed_by_user"]), "Detail": r["detail"] or "", "Inputs": r["args_json"]} for r in rows],
                 hide_index=True, width="stretch", column_config={"When": st.column_config.DatetimeColumn(format="D MMM, HH:mm")})


def _calendar() -> None:
    links = calendar_sync.links()
    if links:
        state = calendar_sync.status() or {}
        when = ""
        if state.get("synced_at"):
            seen = datetime.strptime(state["synced_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(get_configured_timezone())
            when = f", last read {seen:%H:%M}" + ("" if seen.date() == today_local() else f" on {seen.day} {seen:%B}")
        st.markdown(f":green[:material/check_circle:] {len(links)} calendar{'s' if len(links) != 1 else ''} connected{when}")
        if state.get("error"):
            st.warning(f"{escape(state['error'])} RAMS is using what it read before.")
        if state.get("synced_at"):
            left_out = f" All-day entries ({state['whole_days']}) are left out, because they rarely mean you're busy all day." if state["whole_days"] else ""
            st.write(f"RAMS plans around {state['events']} event{'s' if state['events'] != 1 else ''} in the next {calendar_sync.DAYS_AHEAD} days.{left_out}")
        with st.container(horizontal=True):
            if st.button("Sync now", icon=":material/sync:", type="primary"):
                _sync(calendar_sync.sync)
            if st.button("Disconnect", type="tertiary"):
                confirm("Disconnect your calendar? Its events are removed from RAMS. Nothing changes in the calendar itself.", calendar_sync.disconnect, "Disconnected.", "Disconnect")
        st.caption(f"RAMS checks every {calendar_sync.EVERY_MINUTES} minutes while it is running. It only reads. To put study sessions in your calendar, use “Add to my calendar” on the Week plan page.")
    else:
        st.write("Connect Google Calendar and RAMS will never plan study over what's in it. RAMS can only read it.")
        st.markdown("1. On a computer, open [Google Calendar settings](https://calendar.google.com/calendar/r/settings).\n"
                    "2. On the left, under **Settings for my calendars**, choose your calendar.\n"
                    "3. Scroll to **Integrate calendar** and copy **Secret address in iCal format**, the last box. The public address above it won't work.\n"
                    "4. Paste it below.")
        st.caption("If your college account doesn't show that address, the college has switched it off. Outlook and Apple calendars work too, with their published .ics link.")
    with st.expander("Connect another", expanded=False) if links else st.container():
        with st.form("calendar_link", border=False, clear_on_submit=False):
            link = st.text_input("Private calendar link", type="password", placeholder="https://calendar.google.com/calendar/ical/…/basic.ics",
                                 help="Anyone with this link can read your calendar, so don't share it. It is kept in the .env file on this computer, next to your API keys.")
            if st.form_submit_button("Connect", type="primary"):
                _sync(lambda: calendar_sync.connect(link))
    st.caption("When you chat, RAMS may send your next few events to your AI provider, as it does with your schedule. You can turn that off under AI.")


def _sync(action) -> None:
    try:
        with st.spinner("Reading your calendar"):
            result = action()
    except (ValueError, OSError) as exc:
        st.error(str(exc) if isinstance(exc, ValueError) else "RAMS could not save the link in its .env file.")
        return
    notify(f"Calendar read. {result['added']} added, {result['removed']} removed.")


def _reminders() -> None:
    settings = get_settings()
    if not reminders.supported():
        st.write("Notifications work on macOS, and on Linux with `notify-send`. This computer has neither.")
        return
    on = st.toggle("Show reminders on this computer", settings["reminders"])
    if on != settings["reminders"]:
        save_settings({"reminders": on})
        st.rerun()
    choices = [5, 10, 15, 30]
    lead = st.select_slider("Minutes before a study session", choices, settings["reminder_minutes"], disabled=not on)
    if lead != settings["reminder_minutes"]:
        save_settings({"reminder_minutes": lead})
        st.rerun()
    st.caption("You also get one summary a day, from 8:00, of what is due today and tomorrow. Reminders only arrive while RAMS is running.")
    if st.button("Send a test", disabled=not on):
        if reminders.send("Test reminder", "This is what a RAMS reminder looks like."):
            st.write("Sent. If nothing appeared, allow notifications for Script Editor in System Settings, under Notifications.")
        else:
            st.error("This computer refused to show a notification.")


def render() -> None:
    header("Settings")
    ai, calendar, alerts, data, activity = st.tabs(["AI", "Calendar", "Reminders", "Your data", "Activity"])
    with ai:
        _ai()
    with calendar:
        _calendar()
    with alerts:
        _reminders()
    with data:
        _data()
    with activity:
        _activity()
