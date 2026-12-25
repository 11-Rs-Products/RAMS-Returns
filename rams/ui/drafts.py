"""Drafts: RAMS writes a first version, the student corrects it and sends it themselves."""
from __future__ import annotations

from typing import Any, Dict

import streamlit as st

from rams.ai.writer import write
from rams.services import drafts, opportunities
from rams.services.profile import get_profile
from rams.services.settings import get_settings
from rams.ui.common import confirm, escape, header, notify, page_link
from rams.ui.settings import PROVIDERS, api_key, model_for

HINTS = {
    "application": ("Anything to mention? (optional)", "I can start in January and work 15 hours a week."),
    "follow_up": ("Anything to mention? (optional)", "I applied on Monday."),
    "question": ("What do you want to ask?", "Can second-year students apply? Are the hours flexible?"),
    "email": ("Who is it for, and what should it say?", "Ask Professor Mehta for two more days on the lab report, due Thursday. I was ill on Monday."),
}


def _new() -> None:
    saved = {o["id"]: o for o in opportunities.list_opportunities(limit=200) if opportunities.is_listing(o)}
    kinds = [k for k, (_, about, _) in drafts.KINDS.items() if saved or not about]
    if st.session_state.get("draft_kind") not in kinds:
        st.session_state["draft_kind"] = kinds[0]
    if st.session_state.get("draft_opp") not in saved:
        st.session_state.pop("draft_opp", None)
    with st.container(border=True):
        kind = st.segmented_control("What do you need?", kinds, format_func=lambda k: drafts.KINDS[k][0], key="draft_kind")
        if not kind:
            st.write("Choose one to start.")
            return
        opp = None
        if drafts.KINDS[kind][1]:
            chosen = st.selectbox("For", list(saved), key="draft_opp",
                                  format_func=lambda i: saved[i]["title"] + (f" at {saved[i]['organizer']}" if saved[i]["organizer"] else ""))
            opp = saved[chosen]
            if opp["fee_warning"]:
                st.warning("This listing seems to ask you to pay. Real internships rarely do.", icon=":material/warning:")
        label, example = HINTS[kind]
        purpose = st.text_area(label, placeholder=example, key=f"draft_purpose_{kind}", height=90)
        if st.button("Write a draft", type="primary", icon=":material/edit_note:"):
            _write(kind, purpose, opp)
        st.caption(f"Sends your profile{', the listing' if opp else ''} and what you type here to {PROVIDERS[get_settings()['provider']][0]}.")


def _write(kind: str, purpose: str, opp: Any) -> None:
    settings = get_settings()
    provider = settings["provider"]
    if not api_key(provider):
        st.error(f"Drafts need a {PROVIDERS[provider][0]} API key. Add one in Settings.")
        return
    try:
        with st.spinner("Writing"):
            draft = write(kind, purpose, opp, provider, model_for(settings), api_key(provider))
        made = drafts.save(kind, draft["subject"], draft["body"], purpose, opp["id"] if opp else None)
    except Exception as exc:
        st.error(str(exc))
        return
    st.session_state["draft_open"] = made
    notify("Draft ready. Read it before you send it.")


def _editor(d: Dict[str, Any]) -> None:
    subject = st.text_input("Subject", d["subject"], key=f"ds_{d['id']}")
    body = st.text_area("Message", d["body"], key=f"db_{d['id']}", height=300)
    if (subject, body) != (d["subject"], d["body"]):
        drafts.update(d["id"], subject, body)
    opp = opportunities.get_opportunity(d["opportunity_id"]) if d["opportunity_id"] else None
    issues = drafts.check(f"{subject}\n{body}", d["purpose"], opp)
    for issue in issues:
        st.markdown(f":orange[:material/priority_high:] {escape(issue)}")
    skills = drafts.left_out(body, opp) if d["kind"] == "application" else []
    if skills:
        st.markdown(f":blue[:material/lightbulb:] They ask for {escape(', '.join(skills))}, which you have. Consider mentioning it.")
    if not issues:
        st.markdown(":gray[:small[RAMS found nothing it couldn't trace to your profile, the listing or your request. It can miss things, so read it yourself.]]")
    if d["purpose"]:
        st.caption(f"Written from your request: {escape(d['purpose'])}")
    with st.container(horizontal=True):
        st.link_button("Open in email app", drafts.mailto(subject, body), icon=":material/mail:", type="primary")
        with st.popover("Copy", icon=":material/content_copy:"):
            st.code(body, language=None, wrap_lines=True)
        if st.button("Delete", key=f"dd_{d['id']}", type="tertiary"):
            confirm("Delete this draft?", lambda: drafts.delete(d["id"]), "Deleted.")


def render() -> None:
    header("Drafts", "Application notes and emails, written from your profile. You check them and send them; RAMS can't send anything.")
    profile = get_profile()
    if not (profile["name"] and profile["experience"] and profile["skills"]):
        with st.container(border=True):
            st.write("Drafts are only as good as what RAMS knows. Add your name, skills and one or two things you have done.")
            page_link("about", "Complete your profile")
    _new()
    saved = drafts.list_drafts()
    if saved:
        st.subheader("Your drafts")
        st.caption("Edits are saved when you click outside the box.")
    opened = st.session_state.get("draft_open", saved[0]["id"] if saved else None)
    for d in saved:
        about = d["opportunity_title"] + (f" at {d['organizer']}" if d["organizer"] else "") if d["opportunity_title"] else d["subject"]
        with st.expander(f"{drafts.KINDS[d['kind']][0]}{' · ' + escape(about) if about else ''}", expanded=d["id"] == opened):
            _editor(d)
