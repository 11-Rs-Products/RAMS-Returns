"""Signing in on the website. On a student's own computer none of this appears."""
from __future__ import annotations

import os
from typing import Optional

import streamlit as st
from streamlit.runtime.scriptrunner import get_script_run_ctx

from rams import accounts


def _signed_in() -> Optional[str]:
    """Read from the browser's signed session on every call, so pop-ups and buttons are checked too."""
    if get_script_run_ctx(suppress_warning=True) is None or not st.user.get("is_logged_in"):
        return None
    issuer, subject = st.user.get("iss"), st.user.get("sub")
    return accounts.student_id(str(issuer), str(subject)) if issuer and subject else None


accounts.identify_with(_signed_in)


def _setup_problem() -> Optional[str]:
    try:
        if not st.secrets.get("auth"):
            return "Sign-in is not set up. See docs/WEBSITE.md."
    except FileNotFoundError:
        return "Sign-in is not set up. See docs/WEBSITE.md."
    return accounts.setup_problem()


def _welcome() -> None:
    _, middle, _ = st.columns([1, 2, 1])
    with middle:
        st.title("Know what to do next")
        st.write("RAMS plans your study time around your real week, tells you what to do now, and shows what would slip before you say yes to something new.")
        if st.button(f"Continue with {os.getenv('RAMS_SIGN_IN_NAME', 'Google')}", type="primary"):
            st.login()
        st.caption("RAMS uses your sign-in only to recognise you. It cannot read your email or files. Your tasks, plans and chats are kept apart from everyone else's, "
                   "and you can export or delete them at any time.")


def require(pages) -> None:
    """Lets the page continue only for a signed-in student. `pages` are the addresses that show the welcome page to others."""
    if not accounts.is_website():
        return
    problem = _setup_problem()
    if problem:
        st.error(problem, icon=":material/build:")
        st.stop()
    student = _signed_in()
    if not student:
        st.navigation([st.Page(_welcome, title="RAMS", url_path=name, default=name == "today") for name in pages], position="hidden").run()
        st.stop()
    if st.session_state.get("student") != student:
        st.session_state.clear()  # nothing from whoever used this tab before
        st.session_state["student"] = student
    accounts.save_timezone(st.context.timezone)


def sidebar() -> None:
    if accounts.is_website():
        with st.sidebar:
            st.caption(f"Signed in as {st.user.get('email') or st.user.get('name') or 'you'}")
            if st.button("Sign out", type="tertiary", icon=":material/logout:"):
                st.logout()
