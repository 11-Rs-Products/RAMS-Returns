"""Teams whose members each use their own RAMS account. Only on the website, because the students need a place they all reach.

A shared team is a small RAMS database of its own, so everything in teams.py works on it unchanged. A student gets to it only through
`locate`, which checks every time that they are still a member. What the others see of a student: the name, role and skills they
entered for this team, the tasks they own, and the hours they are free. Never what fills the other hours.
"""
from __future__ import annotations

import re
import secrets
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rams import accounts
from rams.db import get_db, init_db
from rams.services import teams
from rams.services.planning import _min_to_hhmm

# Shared teams appear beside the student's own ones in chat and on the page, so their numbers must not collide.
FIRST_NUMBER = 1_000_000
TEAM = 1  # the only team in each file
INVITE_DAYS = 7
_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # none that look alike
NOT_YOURS = "You are not in this team any more."


# ── Finding a team ──────────────────────────────────────────────────────

def _file(key: str) -> Path:
    if not re.fullmatch(r"[A-Z0-9]{8}", key):
        raise ValueError(NOT_YOURS)
    return accounts.shared_folder() / f"{key}.db"


def _membership(file: Path) -> Optional[Dict[str, Any]]:
    if not file.exists():
        return None
    init_db(db_path=file)
    with get_db(file) as conn:
        row = conn.execute("SELECT * FROM team_members WHERE account = ?;", (accounts.current(),)).fetchone()
    return dict(row) if row else None


def _key(number: int) -> str:
    with get_db() as conn:
        row = conn.execute("SELECT team_key FROM linked_teams WHERE id = ?;", (number - FIRST_NUMBER,)).fetchone()
    if not row:
        raise ValueError(NOT_YOURS)
    return row["team_key"]


def is_shared(team_id: int) -> bool:
    return team_id > FIRST_NUMBER


def locate(team_id: int, db_path=None) -> Tuple[int, Any]:
    """(the team's number, the database it is in) for the functions in teams.py."""
    if not is_shared(team_id):
        return team_id, db_path
    file = _file(_key(team_id))
    if not _membership(file):
        raise ValueError(NOT_YOURS)
    return TEAM, file


def everything(db_path=None) -> List[Dict[str, Any]]:
    """The student's own teams and the shared ones. Forgets shared teams they were removed from."""
    found = [{**t, "shared": False} for t in teams.list_teams(db_path)]
    if not accounts.is_website():
        return found
    with get_db(db_path) as conn:
        links = [dict(r) for r in conn.execute("SELECT * FROM linked_teams ORDER BY id;")]
    for link in links:
        file = _file(link["team_key"])
        if _membership(file):
            with get_db(file) as conn:
                found.append({"id": FIRST_NUMBER + link["id"], "name": conn.execute("SELECT name FROM teams;").fetchone()["name"], "shared": True})
        else:
            with get_db(db_path) as conn:
                conn.execute("DELETE FROM linked_teams WHERE id = ?;", (link["id"],))
    return found


def _link(key: str) -> int:
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO linked_teams (team_key) VALUES (?);", (key,))
        return FIRST_NUMBER + conn.execute("SELECT id FROM linked_teams WHERE team_key = ?;", (key,)).fetchone()["id"]


# ── Sharing, inviting, joining ──────────────────────────────────────────

def share(team_id: int, my_name: str = "") -> int:
    """Moves one of the student's own teams to where teammates can join it. Returns its new number."""
    team = teams._row("teams", team_id, "Team")
    key = "".join(secrets.choice(_LETTERS) for _ in range(8))
    file = _file(key)
    if file.exists():
        raise ValueError("Try again.")
    with get_db() as conn:
        rows = {t: [dict(r) for r in conn.execute(query, (team_id,))] for t, query in {
            "team_members": "SELECT * FROM team_members WHERE team_id = ?;",
            "team_availability": "SELECT a.* FROM team_availability a JOIN team_members m ON m.id = a.member_id WHERE m.team_id = ?;",
            "team_tasks": "SELECT * FROM team_tasks WHERE team_id = ? ORDER BY id;"}.items()}
    me = next((m for m in rows["team_members"] if m["is_self"]), None)
    if me is None:
        name = teams._required(my_name, "Your name")
        if any(m["name"].lower() == name.lower() for m in rows["team_members"]):
            raise ValueError(f"'{name}' is already in this team. Use the name your teammates know you by.")
        me = {"id": max([m["id"] for m in rows["team_members"]] + [0]) + 1, "team_id": team_id, "name": name, "role": None, "skills": None, "weekly_hours": 10}
        rows["team_members"].append(me)
    me.update(is_self=0, account=accounts.current())
    try:
        init_db(db_path=file)
        file.chmod(0o600)
        with get_db(file) as conn:
            conn.execute("BEGIN;")  # the next line only counts inside a transaction
            conn.execute("PRAGMA defer_foreign_keys = ON;")  # a task may wait for one that comes later in the list
            conn.execute("INSERT INTO teams (id, name, owner_account, created_at) VALUES (?, ?, ?, ?);", (TEAM, team["name"], accounts.current(), team["created_at"]))
            for table, entries in rows.items():
                for row in entries:
                    if "team_id" in row:
                        row["team_id"] = TEAM
                    conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))});", list(row.values()))
    except BaseException:
        file.unlink(missing_ok=True)
        raise
    number = _link(key)
    teams.delete_team(team_id)
    share_free_time()
    return number


def invite(team_id: int) -> str:
    """The code that lets someone join. The same one until it runs out."""
    _, file = locate(team_id)
    now = int(time.time())
    with get_db(file) as conn:
        conn.execute("DELETE FROM team_invites WHERE expires_at < ?;", (now + 86400,))
        row = conn.execute("SELECT code FROM team_invites;").fetchone()
        secret = row["code"] if row else "".join(secrets.choice(_LETTERS) for _ in range(12))
        if not row:
            conn.execute("INSERT INTO team_invites (code, expires_at) VALUES (?, ?);", (secret, now + INVITE_DAYS * 86400))
    code = file.stem + secret
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def cancel_invite(team_id: int) -> None:
    _, file = locate(team_id)
    with get_db(file) as conn:
        conn.execute("DELETE FROM team_invites;")


def _opened_by(code: str) -> Path:
    clean = re.sub(r"[\s-]", "", code).upper()
    problem = ValueError("That code doesn't work. It may have run out, so ask your teammate for a new one.")
    if not re.fullmatch(r"[A-Z0-9]{20}", clean):
        raise problem
    file = _file(clean[:8])
    if not file.exists():
        raise problem
    init_db(db_path=file)
    with get_db(file) as conn:
        codes = [r["code"] for r in conn.execute("SELECT code FROM team_invites WHERE expires_at > ?;", (int(time.time()),))]
    if not any(secrets.compare_digest(c, clean[8:]) for c in codes):
        raise problem
    return file


def look_inside(code: str) -> Dict[str, Any]:
    """What someone with a code sees before joining: the team's name, and who is listed but has not joined."""
    file = _opened_by(code)
    with get_db(file) as conn:
        return {"name": conn.execute("SELECT name FROM teams;").fetchone()["name"], "already_in": _membership(file) is not None,
                "waiting": {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM team_members WHERE account IS NULL ORDER BY id;")}}


def join(code: str, name: str = "", member_id: Optional[int] = None) -> int:
    """Joins as someone the team already listed (`member_id`), or as a new member called `name`."""
    file = _opened_by(code)
    if not _membership(file):
        if member_id is None:
            member_id = teams.add_member(TEAM, name, db_path=file)["id"]
        with get_db(file) as conn:
            taken = conn.execute("UPDATE team_members SET account = ? WHERE id = ? AND account IS NULL;", (accounts.current(), member_id)).rowcount == 0
            if taken:
                raise ValueError("Someone else has just joined with that name. Choose another.")
            conn.execute("DELETE FROM team_availability WHERE member_id = ?;", (member_id,))  # their own routine replaces what was guessed
    number = _link(file.stem)
    share_free_time()
    return number


# ── Members ─────────────────────────────────────────────────────────────

def is_owner(team_id: int) -> bool:
    _, file = locate(team_id)
    with get_db(file) as conn:
        return conn.execute("SELECT owner_account FROM teams;").fetchone()["owner_account"] == accounts.current()


def update_me(team_id: int, role: str, skills: str, weekly_hours: float) -> None:
    if weekly_hours < 0:
        raise ValueError("Weekly hours cannot be negative.")
    _, file = locate(team_id)
    with get_db(file) as conn:
        conn.execute("UPDATE team_members SET role = ?, skills = ?, weekly_hours = ? WHERE account = ?;",
                     (role.strip() or None, skills.strip() or None, weekly_hours, accounts.current()))


def remove_member(team_id: int, member_id: int) -> None:
    """Anyone may remove someone who never joined. Only whoever started the team removes someone who did."""
    _, file = locate(team_id)
    member = teams._row("team_members", member_id, "Member", file)
    if member["account"] == accounts.current():
        raise ValueError("To remove yourself, leave the team.")
    if member["account"] and not is_owner(team_id):
        raise ValueError("Only whoever started the team can remove someone who joined.")
    with get_db(file) as conn:
        conn.execute("DELETE FROM team_members WHERE id = ?;", (member_id,))
        if member["account"]:
            conn.execute("DELETE FROM team_invites;")  # or they could come straight back


def leave(team_id: int) -> None:
    """The team goes on without the student. The last one to leave takes it with them."""
    key = _key(team_id)
    file = _file(key)
    if _membership(file):
        with get_db(file) as conn:
            conn.execute("DELETE FROM team_members WHERE account = ?;", (accounts.current(),))
            others = conn.execute("SELECT account FROM team_members WHERE account IS NOT NULL ORDER BY id LIMIT 1;").fetchone()
            if others:
                conn.execute("UPDATE teams SET owner_account = ? WHERE owner_account = ?;", (others["account"], accounts.current()))
        if not others:
            file.unlink()
    with get_db() as conn:
        conn.execute("DELETE FROM linked_teams WHERE team_key = ?;", (key,))


def delete(team_id: int) -> None:
    """For everyone. The others stop seeing it the next time they look."""
    if not is_owner(team_id):
        raise ValueError("Only whoever started the team can delete it.")
    key = _key(team_id)
    _file(key).unlink()
    with get_db() as conn:
        conn.execute("DELETE FROM linked_teams WHERE team_key = ?;", (key,))


def leave_all() -> None:
    for team in everything():
        if team["shared"]:
            leave(team["id"])


# ── Free time ───────────────────────────────────────────────────────────

def share_free_time() -> None:
    """Copies the student's free hours, and nothing else from their routine, into each shared team."""
    if not accounts.is_website():
        return
    shared = [t for t in everything() if t["shared"]]
    if not shared:
        return
    mine = sorted((day, _min_to_hhmm(start), _min_to_hhmm(end)) for day, windows in teams.own_free_time().items() for start, end in windows)
    for team in shared:
        _, file = locate(team["id"])
        with get_db(file) as conn:
            me = conn.execute("SELECT id FROM team_members WHERE account = ?;", (accounts.current(),)).fetchone()
            have = sorted(tuple(r) for r in conn.execute("SELECT day_of_week, start_time, end_time FROM team_availability WHERE member_id = ?;", (me["id"],)))
            if have != mine:
                conn.execute("DELETE FROM team_availability WHERE member_id = ?;", (me["id"],))
                conn.executemany("INSERT INTO team_availability (member_id, day_of_week, start_time, end_time) VALUES (?, ?, ?, ?);", [(me["id"], *w) for w in mine])
