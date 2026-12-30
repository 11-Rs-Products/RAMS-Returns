"""Talking to RAMS and having the answers read aloud."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Optional

import streamlit as st
import streamlit.components.v1 as components

from rams.ai.voice import speakable, write_down
from rams.services.settings import save_settings
from rams.ui.common import page_link


def controls(settings, listening_key: str) -> Optional[str]:
    """The recorder and the read-aloud switch. Returns what was said, once per recording."""
    said = None
    with st.container(horizontal=True, vertical_alignment="center"):
        if listening_key:
            count = st.session_state.setdefault("recordings", 0)
            sound = st.audio_input("Speak to RAMS", key=f"recording_{count}", label_visibility="collapsed", width=320)
            if sound:
                said = _hear(sound, listening_key)
        aloud = st.toggle("Read answers aloud", settings["read_aloud"], key="read_aloud")
        if aloud != settings["read_aloud"]:
            save_settings({"read_aloud": aloud})
            if not aloud:
                _run("speech.cancel();")
    if not listening_key:
        st.caption("Speaking to RAMS needs a Google Gemini key, because the other AI can't listen.")
        page_link("settings", "Add a Gemini key", "key")
    return said


def _hear(sound, key: str) -> Optional[str]:
    data = sound.getvalue()
    mark = hashlib.sha256(data).hexdigest()
    if st.session_state.get("heard") == mark:  # the page ran again with the same recording
        return None
    st.session_state["heard"] = mark
    try:
        with st.spinner("Listening"):
            said = write_down(data, sound.type, key)
    except ValueError as exc:
        st.error(str(exc))
        return None
    if not said:
        st.warning("RAMS couldn't hear any words. Check your microphone and try again.")
        return None
    st.session_state["recordings"] += 1  # an empty recorder for next time
    return said


def say(answer: str) -> None:
    """Reads the answer with the browser's own voice, so the text goes nowhere new."""
    # Chrome stops in the middle of long texts, so each sentence is handed over on its own.
    pieces = [p.strip() for p in re.split(r"(?<=[^\d\s][.!?])\s+|\n", speakable(answer)) if re.search(r"\w", p)]
    if not pieces:
        return
    text = json.dumps(pieces).replace("<", "\\u003c")
    _run(f"speech.cancel(); for (const piece of {text}) speech.speak(new root.SpeechSynthesisUtterance(piece));")


def _run(script: str) -> None:
    # The page around this frame does the talking: browsers only let a page speak that the student has clicked in.
    components.html(f"<script>const root = window.parent, speech = root.speechSynthesis; if (speech) {{ {script} }}</script>", height=0)


def read_new_answer() -> None:
    """Speaks an answer that has just been written, or stops when asked to."""
    if st.session_state.pop("hush", False):
        _run("speech.cancel();")
    if "say" in st.session_state:
        say(st.session_state.pop("say"))
        # Remembered by the click itself, because this button is gone when the page runs again.
        st.button("Stop reading", icon=":material/volume_off:", type="tertiary", on_click=st.session_state.update, kwargs={"hush": True})
