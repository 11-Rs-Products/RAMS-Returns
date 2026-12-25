"""What RAMS knows about the student, all of it correctable."""
from __future__ import annotations

from typing import Any, Dict

import streamlit as st

from rams.services import memory
from rams.services.profile import FIELDS, get_profile, save_profile
from rams.ui.common import attempt, confirm, escape, header, notify


def _name(key: str) -> str:
    return key.replace("_", " ").capitalize()


@st.dialog("Edit")
def _edit(m: Dict[str, Any]) -> None:
    with st.form("memory_edit", border=False):
        value = st.text_area(_name(m["key"]), m["value"])
        if st.form_submit_button("Save", type="primary"):
            if not value.strip():
                st.error("This cannot be empty. Use Forget to remove it.")
            else:
                attempt(lambda: memory.update_memory_manual(m["id"], m["category"], m["key"], value) and None, "Saved.")
    earlier = [h for h in memory.get_memory_history(m["id"]) if h["old_value"]]
    if earlier:
        st.markdown("**Earlier values**")
        for h in earlier[:10]:
            heard = " (heard, not saved)" if h["change_type"] == "conflict" else ""
            st.caption(f"{h['changed_at'][:10]}: {escape(h['new_value'] if heard else h['old_value'])}{heard}")


def conflicts() -> None:
    for c in memory.pending_conflicts():
        with st.container(border=True):
            st.markdown(f":material/help: **Which is right for {escape(_name(c['key']).lower())}?**")
            with st.container(horizontal=True):
                keep = st.button(c["value"][:80], key=f"keep_{c['id']}")
                new = c["proposed_value"] and st.button(c["proposed_value"][:80], key=f"take_{c['id']}")
            if keep or new:
                memory.resolve_conflict(c["id"], bool(new))
                notify("Thanks, updated.")


def render() -> None:
    header("About me", "RAMS uses this to match opportunities, write drafts and personalise answers.")
    conflicts()
    profile = get_profile()
    with st.form("profile"):
        a, b = st.columns(2)
        values = {
            "name": a.text_input("Your name", profile["name"], help="Signs your drafts."),
            "education": b.text_input("Course and year", profile["education"], placeholder="BTech, 2nd year"),
            "location": a.text_input("Country or city", profile["location"], placeholder="India"),
            "skills": b.text_input("Skills", profile["skills"], placeholder="Python, SQL, learning React"),
            "interests": a.text_input("Interests", profile["interests"], placeholder="AI, health, climate"),
        }
        values["experience"] = st.text_area("Projects and experience", profile["experience"], height=100,
                                            placeholder="Built a Flask app that tracks library books. Volunteered as a maths tutor for a year.",
                                            help="RAMS uses only this, and your skills, when it drafts an application. Anything you leave out won't be mentioned.")
        if st.form_submit_button("Save", type="primary"):
            attempt(lambda: save_profile(values), "Profile saved.")

    st.subheader("Learned from your chats")
    in_form = set(FIELDS.values())
    others = [m for m in memory.get_memories() if (m["category"], m["key"]) not in in_form]
    if not others:
        st.write("Nothing yet. RAMS notes lasting facts you mention in Chat, and you can correct or remove them here.")
        return
    words = st.text_input("Search", placeholder="Search", label_visibility="collapsed").strip().lower() if len(others) > 8 else ""
    for m in others:
        if words not in f"{m['key']} {m['value']} {m['category']}".lower():
            continue
        text, buttons = st.columns([4, 2], vertical_alignment="center")
        text.markdown(f"**{escape(_name(m['key']))}**  \n{escape(m['value'])}")
        with buttons.container(horizontal=True, horizontal_alignment="right"):
            if st.button("Edit", key=f"me_{m['id']}", type="tertiary"):
                _edit(m)
            if st.button("Forget", key=f"mf_{m['id']}", type="tertiary"):
                confirm(f"Forget “{escape(m['value'][:120])}”?", lambda m=m: memory.delete_memory(m["id"]) and None, "Forgotten.", "Forget")
