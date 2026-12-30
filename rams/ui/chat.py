"""Chat with RAMS. The model plans and explains; ordinary code does the work."""
from __future__ import annotations

import logging
import threading
import uuid

import streamlit as st

from rams import accounts
from rams.ai.chat import stream_chat_response
from rams.ai.context import build_enriched_system_prompt, build_history_context
from rams.ai.memory_extractor import extract_and_save_memories
from rams.services.conversations import delete_conversation, load_all_conversations, load_messages, save_message
from rams.services.settings import get_settings
from rams.ui import voice
from rams.ui.about import conflicts
from rams.ui.common import confirm, page_link, pending_approvals
from rams.ui.settings import PROVIDERS, api_key, model_for

logger = logging.getLogger(__name__)

PERSONA = ("You are RAMS, a calm, practical planning assistant for a student. You help them decide what to do next, "
           "when to do it, and whether they have time for something new.")
AVATARS = {"user": ":material/person:", "assistant": ":material/event_available:"}
SUGGESTIONS = ["What should I do now?", "Plan my week", "I have a maths test on Friday, 4 hours of revision", "Do I have time for a hackathon?", "Find paid part-time internships for me"]


def _open(conversation_id: str) -> None:
    st.session_state["conversation_id"] = conversation_id
    st.session_state["messages"] = [{"role": m["role"], "content": m["content"]} for m in load_messages(conversation_id)
                                    if m["role"] in ("user", "assistant")]


def _forget(conversation_id: str) -> None:
    delete_conversation(conversation_id)
    if conversation_id == st.session_state["conversation_id"]:
        _open(uuid.uuid4().hex)


def _sidebar() -> None:
    with st.sidebar:
        if st.button("New chat", icon=":material/add:", width="stretch"):
            _open(uuid.uuid4().hex)
            st.rerun()
        history = load_all_conversations()
        if history:
            st.caption("Recent chats")
        for c in history[:15]:
            current = c["conversation_id"] == st.session_state["conversation_id"]
            if st.button(c["title"] if len(c["title"]) <= 28 else c["title"][:27].rstrip() + "…", key=f"open_{c['conversation_id']}", type="secondary" if current else "tertiary", width="stretch"):
                _open(c["conversation_id"])
                st.rerun()
        if st.session_state["messages"] and st.button("Delete this chat", icon=":material/delete:", type="tertiary"):
            chosen = st.session_state["conversation_id"]
            confirm("Delete this chat? Tasks and plans made in it stay.", lambda: _forget(chosen) and None, "Chat deleted.")


def _learn(student: str, recent, message_id: int, provider: str, model: str, key: str, learned: list) -> None:
    """Notes lasting facts after the reply. Runs in the background, so it must not touch Streamlit."""
    try:
        with accounts.acting_as(student):
            saved = extract_and_save_memories(recent, source_message_id=message_id, api_key=key, model=model, provider=provider)
        learned.extend(m["key"].replace("_", " ") for m in saved or [])
    except Exception as exc:
        logger.warning("Could not extract memories: %s", exc)


def _reply(prompt: str, settings, key: str) -> None:
    conversation, messages = st.session_state["conversation_id"], st.session_state["messages"]
    messages.append({"role": "user", "content": prompt})
    message_id = save_message(conversation, "user", prompt)
    with st.chat_message("user", avatar=AVATARS["user"]):
        st.markdown(prompt)
    system = build_enriched_system_prompt(PERSONA, prompt) if settings["use_memory"] else PERSONA
    answered = True
    with st.chat_message("assistant", avatar=AVATARS["assistant"]):
        try:
            with st.spinner("Thinking", show_time=False):
                stream = stream_chat_response(build_history_context(conversation, messages), model=model_for(settings), api_key=key,
                                              system_instruction=system, enable_tools=settings["use_tools"], provider=settings["provider"])
                answer = st.write_stream(stream)
        except Exception as exc:
            logger.exception("Chat failed")
            answered, answer = False, f"I could not answer: {exc}"
            st.error(answer)
    if not answered:
        # Let the student retry without a dangling error in the saved history.
        messages.append({"role": "assistant", "content": answer})
        return
    messages.append({"role": "assistant", "content": answer})
    save_message(conversation, "assistant", answer)
    if settings["read_aloud"]:
        st.session_state["say"] = answer  # read out on the next run, because this one ends below
    if settings["learn_memories"]:
        threading.Thread(target=_learn, daemon=True, args=(
            accounts.current(), messages[-4:], message_id, settings["provider"], model_for(settings), key, st.session_state["learned"])).start()
    st.rerun()  # shows the chat in the sidebar, and Confirm buttons for anything it asked to do


def render() -> None:
    if "messages" not in st.session_state or "conversation_id" not in st.session_state:
        _open(uuid.uuid4().hex)
    _sidebar()
    learned = st.session_state.setdefault("learned", [])  # filled in the background by _learn
    if learned:
        st.toast("Noted: " + ", ".join(learned[:3]) + ". See About me.")
        learned.clear()
    settings = get_settings()
    key = api_key(settings["provider"])

    for message in st.session_state["messages"]:
        with st.chat_message(message["role"], avatar=AVATARS[message["role"]]):
            st.markdown(message["content"])
    pending_approvals()
    conflicts()
    voice.read_new_answer()

    if not key:
        st.info(f"Chat needs a {PROVIDERS[settings['provider']][0]} API key. Everything else in RAMS works without one.")
        page_link("settings", "Open settings")
    chosen, welcome = None, st.empty()
    if not st.session_state["messages"]:
        with welcome.container():
            st.title("What do you need to get done?")
            st.caption("Tell RAMS about tasks, classes and plans in your own words.")
            if key:
                chosen = st.pills("Try", SUGGESTIONS, key="suggestion", label_visibility="collapsed")
    # The answer appears here, above the recorder.
    answer = st.container()
    spoken = voice.controls(settings, api_key("gemini")) if key else None
    typed = st.chat_input("Message RAMS", disabled=not key)
    if key and (typed or chosen or spoken):
        welcome.empty()
        with answer:
            _reply(typed or chosen or spoken, settings, key)
