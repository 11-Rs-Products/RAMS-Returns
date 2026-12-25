"""AI provider, chat behaviour, the student's data and the activity log."""
from __future__ import annotations

import os
from datetime import datetime, timezone

import streamlit as st

from rams.ai.chat import DEFAULT_MODEL, RECOMMENDED_MODELS, list_available_models
from rams.ai.nvidia import DEFAULT_NVIDIA_MODEL
from rams.ai.runtime import list_action_log
from rams.integrations.openshell import verify_openshell_sandbox
from rams.integrations.status import openshell_status
from rams.services.data_export import erase_everything, export_json
from rams.services.settings import get_settings, save_settings
from rams.timeutil import get_configured_timezone, today_local
from rams.ui.common import escape, header, notify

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
    st.write("This permanently deletes your tasks, plans, routine, chats, teams, opportunities and settings. It cannot be undone, so export first if you might want them.")
    if st.text_input("Type ERASE to confirm") == "ERASE" and st.button("Erase everything", type="primary"):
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


def _advanced() -> None:
    st.markdown("**OpenShell sandbox**")
    status = openshell_status()
    if not status["available"]:
        st.write("Not installed. This is optional; see `docs/OPENSHELL.md`.")
        return
    st.write(f"Installed ({status['version']}). Gateway {'reachable' if status['gateway_reachable'] else 'not reachable'}. RAMS itself does not run inside it.")
    name = st.text_input("Name of an existing sandbox")
    if st.button("Test the sandbox", disabled=not name.strip()):
        try:
            result = verify_openshell_sandbox(name.strip())
        except ValueError as exc:
            result = {"success": False, "error": str(exc)}
        if result["success"]:
            st.success("The sandbox ran the test command.")
        else:
            st.error(escape(result.get("error") or result.get("stderr") or "The sandbox command failed."))


def render() -> None:
    header("Settings")
    ai, data, activity, advanced = st.tabs(["AI", "Your data", "Activity", "Advanced"])
    with ai:
        _ai()
    with data:
        _data()
    with activity:
        _activity()
    with advanced:
        _advanced()
