"""Hackathons and competitions: matches, search, capacity check and tracking."""
from __future__ import annotations

from typing import Any, Dict, List

import streamlit as st

from rams.services import opportunities, pipeline
from rams.services.eligibility import AVAIL_CLOSED, AVAIL_UNKNOWN, compute_application_availability
from rams.services.profile import get_profile
from rams.services.ranking import DEFAULT_WEIGHTS, rank_student_opportunities
from rams.ui.common import as_date, attempt, confirm, duration, escape, header, nice_day, notify, page_link

DIMENSIONS = {
    "eligibility": "Eligibility", "interest_relevance": "Your interests", "skills_match": "Your skills",
    "deadline_feasibility": "Time to deadline", "learning_career_value": "Learning value", "workload_compatibility": "Room in your week",
}
ELIGIBILITY = {"eligible": ("Eligible", "green"), "ineligible": ("Not eligible", "red")}
VERDICTS = {"fits": st.success, "tight": st.warning, "does_not_fit": st.error}


def _type_name(kind: str) -> str:
    return kind.replace("_", " ").capitalize()


@st.dialog("Do I have time for this?", width="medium")
def _capacity(opportunity: Dict[str, Any]) -> None:
    st.markdown(f"**{escape(opportunity['title'])}**")
    a, b = st.columns(2, vertical_alignment="bottom")
    hours = a.number_input("Hours it will take you", 1.0, 300.0, float(pipeline.DEFAULT_HOURS), 1.0, help="20 hours is a common guess for a weekend hackathon.")
    registered = b.checkbox("I'm already registered")
    result = pipeline.check_capacity(opportunity["id"], hours, registered)
    VERDICTS.get(result["verdict"], st.info)(result["message"])
    for warning in result.get("warnings", []):
        st.caption(warning)
    if not result["success"]:
        return
    needed = sum(t["estimated_minutes"] for t in result["proposed_tasks"])
    a, b = st.columns(2)
    a.metric("You have free", f"{result['free_hours']:g}h", help=f"Until {nice_day(result['finish_by'])}, after your existing work.")
    b.metric("It needs", duration(needed))
    st.markdown("**Tasks RAMS would add**")
    for t in result["proposed_tasks"]:
        step = t["title"].rsplit(": ", 1)[-1].capitalize()
        st.markdown(f"{step} :gray[· {duration(t['estimated_minutes'])} · by {nice_day(t['due_at'])}]")
    if st.button("Add these tasks" if result["verdict"] != "does_not_fit" else "Add them anyway", type="primary"):
        attempt(lambda: pipeline.pursue(opportunity["id"], hours, registered, confirmed=True) and None,
                "Tasks added. Replan your week to schedule them.")


@st.dialog("Edit dates")
def _edit_dates(o: Dict[str, Any]) -> None:
    st.markdown(f"**{escape(o['title'])}**")
    st.caption("Check these on the official page.")
    with st.form("opp_dates", border=False):
        register = st.date_input("Register by", as_date(o["registration_deadline"] or o["application_deadline"]), format="DD/MM/YYYY")
        finish = st.date_input("Submit by, or last day of the event", as_date(o["submission_deadline"] or o["event_end_date"]), format="DD/MM/YYYY")
        if st.form_submit_button("Save", type="primary"):
            if register and finish and finish < register:
                st.error("The last day cannot be before registration closes.")
            else:
                field = "application_deadline" if o["application_deadline"] and not o["registration_deadline"] else "registration_deadline"
                attempt(lambda: opportunities.set_dates(o["id"], {
                    field: register.isoformat() if register else None,
                    "submission_deadline": finish.isoformat() if finish else None}), "Dates saved.")


def _actions(o: Dict[str, Any], primary: bool = True) -> None:
    with st.container(horizontal=True):
        if primary and st.button("Do I have time?", key=f"cap_{o['id']}", type="primary"):
            _capacity(o)
        link = o["registration_url"] or o["official_source_url"] or o["source_url"]
        if link:
            st.link_button("Open page", link, icon=":material/open_in_new:")
        if st.button("Edit dates", key=f"dates_{o['id']}", type="secondary" if primary else "primary"):
            _edit_dates(o)
        if st.button("Remove", key=f"rm_{o['id']}", type="tertiary"):
            confirm(f"Remove “{escape(o['title'])}”? Tasks you already added for it stay.", lambda: opportunities.delete_opportunity(o["id"]), "Removed.", "Remove")


def _card(o: Dict[str, Any], r: Dict[str, Any]) -> None:
    with st.container(border=True):
        text, score = st.columns([5, 1], vertical_alignment="center")
        deadline = o["registration_deadline"] or o["application_deadline"]
        facts = [_type_name(o["opportunity_type"]), o["platform"] or o["organizer"], "Online" if o["is_online"] else o["location"]]
        text.markdown(f"#### {escape(o['title'])}\n:gray[:small[{' · '.join(escape(f) for f in facts if f)}]]")
        score.metric("Match", f"{r['overall_score']:.0f}", help="Out of 100. Open “Why this score” for the breakdown.")
        label, color = ELIGIBILITY.get(r["eligibility_status"], ("Eligibility unconfirmed", "orange"))
        closes = nice_day(deadline)
        closes = closes.lower() if closes in ("Today", "Tomorrow") else closes
        soon = r["application_availability"] == "closing_soon"
        st.markdown(f":{color}-badge[{label}] :{'orange' if soon else 'gray'}-badge[Register by {closes}]")
        notes = r["explanation"]
        for line in notes["main_advantages"][:2]:
            st.markdown(f":green[:material/check:] {escape(line)}")
        for line in notes["potential_concerns"][:2]:
            st.markdown(f":orange[:material/priority_high:] {escape(line)}")
        _actions(o)
        with st.expander("Why this score"):
            for key, name in DIMENSIONS.items():
                part = r["score_breakdown"][key]
                most = part.get("max_points") or DEFAULT_WEIGHTS[key]
                st.progress(min(1.0, part["score"] / most), text=f"**{name}** {part['score']:g} of {most:g}")
                st.caption(escape(part["explanation"]))


def _matches(saved: Dict[int, Dict[str, Any]]) -> None:
    if not saved:
        st.write("Nothing saved yet. Search for hackathons, or add one you already know about, under Find.")
        return
    if not all(get_profile()[f] for f in ("education", "skills", "interests")):
        with st.container(border=True):
            st.write("Scores are rough until RAMS knows your course, skills and interests.")
            page_link("about", "Complete your profile")
    if st.button("Check for changes", icon=":material/refresh:", help="Asks Unstop and Devpost for the latest dates."):
        with st.spinner("Checking your saved listings"):
            counts = opportunities.refresh_saved()
        missed = f" {counts['failed']} could not be checked." if counts["failed"] else ""
        notify(f"Checked {counts['checked']}. {counts['closed']} have closed.{missed}")
    # Scored on every visit, so results always reflect today's date, tasks and profile.
    ranked = rank_student_opportunities(active_only=True)["ranked_opportunities"]
    if not ranked:
        st.write("None of your saved opportunities is open with a known deadline.")
    for r in ranked:
        _card(saved[r["opportunity_id"]], r)

    state = {i: compute_application_availability(o)[0] for i, o in saved.items()}
    tracked = {r["opportunity_id"] for r in pipeline.get_pipeline()}
    old = [o for i, o in saved.items() if i not in tracked and (state[i] == AVAIL_CLOSED or not opportunities.is_listing(o))]
    unknown = [o for i, o in saved.items() if state[i] == AVAIL_UNKNOWN and opportunities.is_listing(o)]
    if unknown:
        st.subheader("Deadline unknown")
        st.caption("RAMS could not find a deadline. Check the page and enter it to get a score.")
        for o in unknown:
            with st.container(border=True):
                st.markdown(f"**{escape(o['title'])}**")
                _actions(o, primary=False)
    if old:
        with st.expander(f"Closed or not real listings ({len(old)})"):
            for o in old:
                st.markdown(f":gray[{escape(o['title'])}]")
            if st.button("Remove these", key="rm_old"):
                confirm(f"Remove these {len(old)} from your saved list?",
                        lambda: [opportunities.delete_opportunity(o["id"]) for o in old] and None, "Removed.", "Remove")


def _find() -> None:
    st.subheader("Search Unstop and Devpost")
    st.caption("Only shows what you can still register for.")
    kinds = sorted(opportunities.ALLOWED_TYPES, key=lambda k: k != "hackathon")
    with st.form("opp_search"):
        a, b = st.columns([3, 1])
        query = a.text_input("What are you looking for?", placeholder="Online AI hackathons for students")
        kind = b.selectbox("Type", kinds, format_func=_type_name)
        go = st.form_submit_button("Search", type="primary", icon=":material/search:")
    if go and not query.strip():
        st.error("Type what you are looking for first.")
    elif go:
        with st.spinner("Searching"):
            result = opportunities.discover_opportunities(query, kind)
        if not result["success"]:
            st.error(f"The search did not run: {result['error']}")
        elif not result["saved"]:
            st.warning("Nothing open matches that. Try one or two topic words, such as “AI” or “web”.")
        else:
            down = f" {' and '.join(result['unreachable'])} could not be reached." if result.get("unreachable") else ""
            notify(f"Found {len(result['saved'])} you can still enter. See them under For you.{down}")

    st.subheader("Add one yourself")
    with st.form("opp_add", clear_on_submit=True):
        title = st.text_input("Name")
        a, b = st.columns(2)
        kind = a.selectbox("Type", kinds, format_func=_type_name)
        url = b.text_input("Link (optional)", placeholder="https://")
        register = a.date_input("Register by", value=None, format="DD/MM/YYYY")
        finish = b.date_input("Submit by, or last day of the event", value=None, format="DD/MM/YYYY")
        skills = a.text_input("Skills needed (optional)")
        level = b.text_input("Who can enter (optional)", placeholder="Undergraduate students")
        online = st.checkbox("It's online", value=True)
        if st.form_submit_button("Add", type="primary"):
            attempt(lambda: opportunities.add_own({
                "title": title, "opportunity_type": kind, "source_url": url.strip() or None, "is_online": online,
                "registration_deadline": register.isoformat() if register else None,
                "submission_deadline": finish.isoformat() if finish else None,
                "required_skills": skills.strip() or None, "eligible_education_levels": level.strip() or None}) and None, "Opportunity added.")


def _tracking(rows: List[Dict[str, Any]]) -> None:
    if not rows:
        st.write("When you add an opportunity's tasks to your list, you can follow its progress here.")
    for r in rows:
        name, stage = st.columns([3, 2], vertical_alignment="center")
        progress = f" · {r['tasks_done']} of {r['task_count']} tasks done" if r["task_count"] else ""
        ends = r["submission_deadline"] or r["event_end_date"]
        name.markdown(f"**{escape(r['title'])}**  \n:gray[:small[{'Ends ' + nice_day(ends) if ends else 'End date unknown'}{progress}]]")
        new = stage.selectbox("Stage", pipeline.STAGES, pipeline.STAGES.index(r["stage"]), key=f"stage_{r['opportunity_id']}_{r['stage']}",
                              format_func=_type_name, label_visibility="collapsed")
        if new != r["stage"]:
            notify(pipeline.set_stage(r["opportunity_id"], new)["message"])


def render() -> None:
    header("Opportunities", "Find hackathons and competitions, and see whether you actually have time.")
    saved = {o["id"]: o for o in opportunities.list_opportunities(limit=200)}
    matches, find, tracking = st.tabs(["For you", "Find", "Tracking"])
    with matches:
        _matches(saved)
    with find:
        _find()
    with tracking:
        _tracking(pipeline.get_pipeline())
