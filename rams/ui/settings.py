"""AI provider, chat behaviour, the student's data and the activity log."""
from __future__ import annotations

import os
from datetime import datetime, timezone

import streamlit as st

from rams import accounts
from rams.ai.chat import DEFAULT_MODEL, RECOMMENDED_MODELS, list_available_models
from rams.ai.nvidia import DEFAULT_NVIDIA_MODEL
from rams.ai.runtime import list_action_log
from rams.services import calendar_sync, reminders
from rams.services.data_export import erase_everything, export_json
from rams.services.settings import get_settings, save_settings
from rams.timeutil import get_configured_timezone, today_local
from rams.ui.common import confirm, escape, header, nice_day, notify, page_link

KEY_PAGES = {"gemini": "https://aistudio.google.com/apikey", "nvidia": "https://build.nvidia.com/settings/api-keys"}
PROVIDERS = {"gemini": ("Google Gemini", "GEMINI_API_KEY"), "nvidia": ("NVIDIA Nemotron", "NVIDIA_API_KEY")}


def api_key(provider: str) -> str:
    return accounts.get_secret(PROVIDERS[provider][1])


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

    _key(provider)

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


def _key(provider: str) -> None:
    name, variable = PROVIDERS[provider]
    has_key = bool(api_key(provider))
    if has_key:
        st.markdown(":green[:material/check_circle:] API key found")
    else:
        st.info(f"Chat needs your own {name} key. Everything else in RAMS works without one. [Get a key]({KEY_PAGES[provider]}), then paste it here.", icon=":material/key:")
    with st.expander("Change or remove the key") if has_key else st.container():
        with st.form("api_key", border=False):
            typed = st.text_input("API key", type="password", key=f"key_{provider}_{has_key}",
                                  help="Kept encrypted in your private storage, and used only when you ask the AI for something." if accounts.is_website()
                                  else "Kept in the .env file on this computer, and never in the database or an export.")
            if st.form_submit_button("Save key", type="secondary" if has_key else "primary") and typed.strip():
                if len(typed.split()) != 1:
                    st.error("That is not a key. Paste only the key, without spaces.")
                else:
                    accounts.save_secret(variable, typed.strip())
                    st.session_state.pop(f"key_{provider}_{has_key}", None)
                    notify("Key saved.")
        if has_key and st.button("Remove key", type="tertiary"):
            confirm(f"Remove your {name} key from RAMS? Chat stops until you add one.", lambda: accounts.save_secret(variable, ""), "Key removed.", "Remove")


def _data() -> None:
    where = ("Everything is kept in your own private storage on the RAMS website, apart from other students'. The people who run the website could open it, so don't put passwords in RAMS."
             if accounts.is_website() else "Everything is stored in one file on this computer.")
    st.write(f"{where} When you chat, your message and the context above it go to your AI provider.")
    st.download_button("Export everything", export_json(), file_name=f"rams-export-{today_local()}.json", mime="application/json",
                       icon=":material/download:")
    st.caption(f"Times use the {get_configured_timezone()} time zone" + (", from your browser." if accounts.is_website() else ". Change it with `RAMS_TIMEZONE` in `.env`."))
    st.subheader("Erase")
    if st.button("Erase all my data", icon=":material/delete_forever:"):
        _erase()
    if accounts.is_website() and st.button("Delete my account", icon=":material/person_remove:"):
        _delete_account()


@st.dialog("Delete your account?")
def _delete_account() -> None:
    st.write("This permanently deletes everything RAMS keeps about you on this website, including your saved keys and calendar links, and signs you out. It cannot be undone, so export first if you might want your data.")
    if st.text_input("Type DELETE to confirm") == "DELETE" and st.button("Delete my account", type="primary", key="really_delete"):
        calendar_sync.disconnect()  # waits for a sync that is running
        accounts.delete_account()
        st.logout()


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
    calendars = calendar_sync.status()
    if calendars:
        for c in calendars:
            _calendar_row(c)
        with st.container(horizontal=True):
            if st.button("Sync now", icon=":material/sync:", type="primary"):
                _sync(calendar_sync.sync)
            if st.button("Disconnect all" if len(calendars) > 1 else "Disconnect", type="tertiary"):
                confirm("Disconnect from RAMS? The events and what you chose for them are removed. Nothing changes in the calendar itself.", calendar_sync.disconnect, "Disconnected.", "Disconnect")
        st.caption(f"RAMS checks every {calendar_sync.EVERY_MINUTES} minutes while it is running. It only reads. To put study sessions in your calendar, use “Add to my calendar” on the Week plan page.")
        _event_choices()
    else:
        st.write("Optional. Connect Google Calendar if you keep meetings, classes or study time in it, and RAMS will plan around them. RAMS can only read it.")
        st.markdown("1. On a computer, open [Google Calendar settings](https://calendar.google.com/calendar/r/settings).\n"
                    "2. On the left, under **Settings for my calendars**, choose your calendar.\n"
                    "3. Scroll to **Integrate calendar** and copy **Secret address in iCal format**, the last box. The public address above it won't work.\n"
                    "4. Paste it below.")
        st.caption("If your college account doesn't show that address, the college has switched it off. Outlook and Apple calendars work too, with their published .ics link.")
    with st.expander("Connect another", expanded=False) if calendars else st.container():
        with st.form("calendar_link", border=False, clear_on_submit=False):
            # The key changes once a link is accepted, so the box does not keep holding it.
            link = st.text_input("Private calendar link", type="password", placeholder="https://calendar.google.com/calendar/ical/…/basic.ics", key=f"calendar_link_{len(calendars)}",
                                 help="Anyone with this link can read your calendar, so don't share it. It is kept with your API keys, never in the database or an export.")
            if st.form_submit_button("Connect", type="primary"):
                _sync(lambda: calendar_sync.connect(link))
    st.caption("When you chat, RAMS may send your next few events to your AI provider, as it does with your schedule. You can turn that off under AI.")


def _calendar_row(c) -> None:
    about = "not read yet"
    if c["synced_at"]:
        seen = datetime.strptime(c["synced_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(get_configured_timezone())
        about = f"{c['events']} event{'s' if c['events'] != 1 else ''} in the next {calendar_sync.DAYS_AHEAD} days"
        if c["whole_days"]:
            about += f", plus {c['whole_days']} all-day (left out)"
        about += f" · read {seen:%H:%M}" + ("" if seen.date() == today_local() else f" on {seen.day} {seen:%B}")
    text, button = st.columns([5, 1], vertical_alignment="center")
    icon = ":orange[:material/warning:]" if c["error"] else ":green[:material/check_circle:]"
    text.markdown(f"{icon} **{escape(c['name'])}**  \n:gray[:small[{about}]]")
    if button.button("Remove", key=f"remove_{c['id']}", type="tertiary"):
        confirm(f"Remove “{escape(c['name'])}” from RAMS? Nothing changes in the calendar itself.", lambda: calendar_sync.remove(c["id"]), "Removed.", "Remove")
    if c["error"]:
        st.warning(f"{escape(c['error'])}" + (" RAMS is using what it read before." if c["synced_at"] else ""))


def _event_choices() -> None:
    events = calendar_sync.upcoming()
    if not events:
        return
    meanings = {"busy": "Keep this time free", "study": "Study during it", "ignore": "Ignore it"}
    st.subheader("What are these events to you?")
    st.write("RAMS keeps time free for all of them until you say otherwise. Ignore the ones you don't go to.")
    with st.container(height=430 if len(events) > 6 else "content", border=len(events) > 6):
        for e in events:
            text, choice = st.columns([3, 2], vertical_alignment="center")
            when = nice_day(e["date"])
            if e["times"] > 1:
                when = f"{e['times']} times, next {when.lower() if when in ('Today', 'Tomorrow') else when}"
            text.markdown(f"**{escape(e['name'])}**  \n:gray[:small[{when} · {e['start_time']}–{e['end_time']}]]")
            picked = choice.selectbox(e["name"], list(meanings), list(meanings).index(e["treat_as"]), format_func=meanings.get,
                                      key=f"use_{e['name']}_{e['treat_as']}", label_visibility="collapsed")
            if picked != e["treat_as"]:
                calendar_sync.choose(e["name"], picked)
                notify("Saved. Your next plan will follow it.")
    page_link("week", "Make a new plan", "calendar_view_week")


def _sync(action) -> None:
    try:
        with st.spinner("Reading your calendar"):
            result = action()
    except (ValueError, OSError) as exc:
        st.error(str(exc) if isinstance(exc, ValueError) else "RAMS could not save the link.")
        return
    if result["errors"]:
        st.rerun()  # the calendar's own row says what went wrong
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
    sections = {"AI": _ai, "Calendar": _calendar, "Reminders": _reminders, "Your data": _data, "Activity": _activity}
    if accounts.is_website():
        del sections["Reminders"]  # these are notifications from the student's own computer
    for tab, show in zip(st.tabs(list(sections)), sections.values()):
        with tab:
            show()
