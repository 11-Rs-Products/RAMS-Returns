"""Pieces shared by every page: messages, confirmation, formatting and the week grid."""
from __future__ import annotations

import html
from datetime import date, time, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional

import streamlit as st

from rams.ai.runtime import list_pending_actions, resolve_pending_action
from rams.services.tasks import complete_task, set_actual_time
from rams.timeutil import due_day_and_cutoff, today_local

PRIORITIES = ["high", "medium", "low"]
PRIORITY_COLORS = {"high": "red", "medium": "orange", "low": "gray"}


PAGE_CSS = """<style>
.stMainBlockContainer{padding-top:4.5rem;max-width:76rem}
/* Rows made with row() stay on one line in narrow windows instead of stacking. */
[class*="st-key-row-"] [data-testid="stHorizontalBlock"]{flex-wrap:nowrap}
[class*="st-key-row-"] [data-testid="stColumn"]{min-width:0}
[data-testid="stPageLink"] a,[data-testid="stPageLink"] a *{white-space:normal;overflow:visible}
@media(max-width:640px){.stMainBlockContainer h1{font-size:1.9rem}}
</style>"""


def row(key: str, widths: List[float]):
    """Columns that never stack, for list rows."""
    return st.container(key=f"row-{key}").columns(widths, vertical_alignment="center")


# ── Navigation ───────────────────────────────────────────────────────────────

def register_pages(pages: Dict[str, Any]) -> None:
    st.session_state["_pages"] = pages


def page_link(name: str, label: str, icon: str = "arrow_forward") -> None:
    page = st.session_state.get("_pages", {}).get(name)
    if page:
        st.page_link(page, label=label, icon=f":material/{icon}:")


def go(name: str) -> None:
    page = st.session_state.get("_pages", {}).get(name)
    if page:
        st.switch_page(page)


def header(title: str, caption: str = "") -> None:
    st.title(title)
    if caption:
        st.caption(caption)


# ── Messages and confirmation ────────────────────────────────────────────────

def notify(message: str, ok: bool = True) -> None:
    """Refresh the page and show a message on it. Anything drawn before a rerun would be lost."""
    st.session_state["_notice"] = (message, ok)
    st.rerun()


def show_notices() -> None:
    message, ok = st.session_state.pop("_notice", (None, True))
    if message and ok:
        st.toast(message, icon=":material/check_circle:")
    elif message:
        st.error(message, icon=":material/error:")


def attempt(action: Callable[[], Any], success: str) -> None:
    """Run a form action; show what the student needs to correct, or confirm that it worked."""
    try:
        result = action()
    except ValueError as exc:
        st.error(str(exc), icon=":material/error:")
        return
    warning = result.get("warning") if isinstance(result, dict) else None
    notify(f"{success} {warning}" if warning else success)


def finish_task(task: Dict[str, Any], message: str) -> None:
    """Marks a task done and asks how long it took, which teaches RAMS the student's pace."""
    complete_task(task["id"])
    if task.get("estimated_minutes"):
        st.session_state["ask_time"] = {k: task[k] for k in ("id", "title", "estimated_minutes")}
    notify(message)


def ask_time_taken() -> None:
    task = st.session_state.get("ask_time")
    if not task:
        return
    guess = task["estimated_minutes"] / 60
    with st.form(f"took_{task['id']}"):
        text, hours, save, skip = st.columns([5, 2, 1, 1], vertical_alignment="bottom")
        text.markdown(f"How long did **{escape(task['title'])}** really take?  \n:gray[:small[You guessed {duration(task['estimated_minutes'])}. "
                      "This teaches RAMS your pace.]]")
        took = hours.number_input("Hours", 0.25, 1000.0, max(0.25, guess), 0.25)
        saved = save.form_submit_button("Save", type="primary")
        if saved or skip.form_submit_button("Skip"):
            del st.session_state["ask_time"]
            if saved:
                try:
                    set_actual_time(task["id"], round(took * 60))
                except ValueError as exc:  # deleted meanwhile
                    notify(str(exc), ok=False)
            st.rerun()


@st.dialog("Are you sure?")
def confirm(question: str, action: Callable[[], Any], done: str, button: str = "Delete") -> None:
    st.write(question)
    yes, no = st.columns(2)
    if yes.button(button, type="primary", width="stretch", key="confirm_yes"):
        attempt(action, done)
    if no.button("Cancel", width="stretch", key="confirm_no"):
        st.rerun()


def pending_approvals() -> None:
    """Requests made from chat that only the student may approve."""
    for item in list_pending_actions():
        with st.container(border=True):
            st.markdown(f":material/front_hand: **RAMS needs your approval**  \n{escape(item['message'])}")
            with st.container(horizontal=True):
                approved = st.button("Confirm", key=f"pa_yes_{item['id']}", type="primary")
                declined = st.button("Cancel", key=f"pa_no_{item['id']}")
            if approved or declined:
                result = resolve_pending_action(item["id"], approved)
                notify(result["message"], result["success"])


# ── Formatting ───────────────────────────────────────────────────────────────

def escape(text: Any) -> str:
    """Show text from the student or the web literally, without Markdown links, images or formatting."""
    out = str(text or "")
    for ch in "\\`*_[]()#<>$~|:":
        out = out.replace(ch, "\\" + ch)
    return " ".join(out.split())


def duration(minutes: Optional[float]) -> str:
    minutes = int(minutes or 0)
    hours, rest = divmod(minutes, 60)
    return " ".join(p for p in (f"{hours}h" if hours else "", f"{rest}m" if rest or not hours else "") if p)


def nice_day(value: Any) -> str:
    """'Today', 'Tomorrow', 'Fri 2 Jan', or with a year when it is not this year."""
    day = value if type(value) is date else due_day_and_cutoff(value)[0] if value else None
    if day is None:
        return "No date"
    today = today_local()
    named = {0: "Today", 1: "Tomorrow", -1: "Yesterday"}.get((day - today).days)
    return named or f"{day:%a} {day.day} {day:%b}" + (f" {day.year}" if day.year != today.year else "")


def as_date(value: Optional[str]) -> Optional[date]:
    return due_day_and_cutoff(value)[0] if value else None


def as_time(value: str) -> time:
    hour, minute = value.split(":")[:2]
    return time(int(hour), int(minute))


def clock(value: time) -> str:
    return value.strftime("%H:%M")


# ── Week grid ────────────────────────────────────────────────────────────────

_GRID_CSS = """<style>
.wk{overflow-x:auto}.wk-in{display:grid;grid-template-columns:2.6rem repeat(7,minmax(6.4rem,1fr));min-width:48rem;font-size:.78rem;line-height:1.25}
.wk-h{padding:.35rem .4rem;font-weight:600;text-align:center;opacity:.75}.wk-h.now{opacity:1;color:#0F9488}
.wk-c{position:relative;border-left:1px solid rgba(128,128,128,.22);background-image:repeating-linear-gradient(to bottom,rgba(128,128,128,.18) 0 1px,transparent 1px var(--h))}
.wk-t{position:relative}.wk-t span{position:absolute;right:.4rem;opacity:.6;transform:translateY(-.1rem)}
.wk-e{position:absolute;box-sizing:border-box;left:3px;right:3px;border-radius:6px;padding:.18rem .4rem;overflow:hidden;border-left:3px solid}
.wk-e b{display:block;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.wk-e i{font-style:normal;opacity:.75}
.wk-e.half{left:50%}
.wk-e.routine{background:rgba(128,128,128,.16);border-color:rgba(128,128,128,.55)}
.wk-e.event{background:rgba(217,119,6,.18);border-color:#D97706}
.wk-e.study{background:rgba(15,148,136,.2);border-color:#0F9488}
.wk-e.done{background:rgba(15,148,136,.08);border-color:rgba(15,148,136,.45);opacity:.65}
.wk-e.skipped{background:transparent;border-color:rgba(128,128,128,.4);opacity:.5;text-decoration:line-through}
.wk-l{display:none}.wk-l h5{margin:.9rem 0 .3rem;padding:0;font-size:.85rem;opacity:.8}.wk-l h5.now{color:#0F9488;opacity:1}
.wk-l .wk-e{position:static;width:100%;margin-bottom:.3rem;padding:.4rem .6rem;display:flex;gap:.7rem;font-size:.85rem}
.wk-l .wk-e i{flex:none;width:6.2rem}.wk-l .wk-e b{white-space:normal}
@media(max-width:640px){.wk{display:none}.wk-l{display:block}.wk-k{padding-left:0}}
.wk-k{display:flex;gap:1rem;font-size:.78rem;padding:.5rem 0 0 2.6rem;opacity:.8}.wk-k span:before{content:"";display:inline-block;width:.6rem;height:.6rem;border-radius:2px;margin-right:.35rem;background:var(--c)}
</style>"""


def _minutes(value: str) -> int:
    hour, minute = value.split(":")[:2]
    return int(hour) * 60 + int(minute)


def week_grid(items: Iterable[Dict[str, Any]], week_start: Optional[date] = None) -> None:
    """
    Draws Monday to Sunday. Each item needs: day (0 to 6), start, end, title and kind
    (routine, event, study, done or skipped). Leave week_start out for a week without dates.
    """
    items = sorted(items, key=lambda i: (i["day"], i["start"]))
    # Sleep would stretch the grid across the night, so show it only where it touches the day.
    # Study is always shown, whatever the hour.
    study = [i for i in items if i["kind"] in ("study", "done", "skipped")]
    daytime = [i for i in items if i in study or _minutes(i["end"]) > 6 * 60 and _minutes(i["start"]) < 23 * 60]
    first = max(6, min([_minutes(i["start"]) // 60 for i in daytime] + [9]))
    first = min([first] + [_minutes(i["start"]) // 60 for i in study])
    last = min(24, max([-(-_minutes(i["end"]) // 60) for i in daytime] + [18]))
    row = 2.7 if last - first <= 18 else 1.9  # rem per hour
    today = today_local()

    cells = ['<div class="wk-h"></div>']
    listed = []  # the same week as a list, for phones
    for n in range(7):
        day = week_start + timedelta(days=n) if week_start else None
        name = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][n]
        cells.append(f'<div class="wk-h{" now" if day == today else ""}">{name}{f" {day.day}" if day else ""}</div>')
    height = f"height:{(last - first) * row}rem;--h:{row}rem"
    hours = "".join(f'<span style="top:{(h - first) * row}rem">{h:02d}</span>' for h in range(first, last))
    cells.append(f'<div class="wk-t" style="{height}">{hours}</div>')
    for n in range(7):
        day = week_start + timedelta(days=n) if week_start else None
        rows = "".join(f'<div class="wk-e {i["kind"]}"><i>{i["start"]}–{i["end"]}</i><b>{html.escape(str(i["title"]))}</b></div>' for i in daytime
                       if i["day"] == n and not (i["kind"] == "routine" and i["start"] == "00:00"))  # last night's sleep
        if rows and not (day and day < today):
            name = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][n]
            listed.append(f'<h5 class="{"now" if day == today else ""}">{name}{f" {day.day}" if day else ""}{" · Today" if day == today else ""}</h5>{rows}')
        blocks, previous_end = [], 0
        for item in (i for i in items if i["day"] == n):
            start, end = max(_minutes(item["start"]), first * 60), min(_minutes(item["end"]), last * 60)
            if end <= start:
                continue
            title, times = html.escape(str(item["title"])), f"{item['start']}–{item['end']}"
            half = " half" if start < previous_end else ""
            style = f"top:{(start / 60 - first) * row}rem;height:{max(1.25, (end - start) / 60 * row - .1)}rem"
            blocks.append(f'<div class="wk-e {item["kind"]}{half}" style="{style}" title="{title} {times}"><b>{title}</b><i>{times}</i></div>')
            previous_end = max(previous_end, end)
        cells.append(f'<div class="wk-c" style="{height}">{"".join(blocks)}</div>')
    kinds = {i["kind"] for i in items}
    names = {"study": ("Study", "#0F9488"), "routine": ("Routine", "#999"), "event": ("One-off", "#D97706")}
    key = "".join(f'<span style="--c:{color}">{label}</span>' for kind, (label, color) in names.items() if kind in kinds)
    st.html(f'{_GRID_CSS}<div class="wk"><div class="wk-in">{"".join(cells)}</div></div><div class="wk-l">{"".join(listed)}</div><div class="wk-k">{key}</div>')


def busy_items(recurring: List[Dict[str, Any]], commitments: List[Dict[str, Any]], week_start: Optional[date] = None) -> List[Dict[str, Any]]:
    from rams.services.availability import ORDERED_WEEKDAYS
    items = [{"day": ORDERED_WEEKDAYS.index(day), "start": r["start_time"], "end": r["end_time"], "title": r["activity_name"], "kind": "routine"}
             for r in recurring for day in r["days_list"]]
    if week_start:
        for c in commitments:
            offset = (date.fromisoformat(c["date"]) - week_start).days
            if 0 <= offset < 7:
                items.append({"day": offset, "start": c["start_time"], "end": c["end_time"], "title": c["activity_name"], "kind": "event"})
    return items
