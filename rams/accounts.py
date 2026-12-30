"""Whose RAMS this is, and where their private things are kept.

On a student's own computer there is one student and no account: the database is in the project folder and keys are in .env.
As a website (RAMS_MODE=website) everyone signs in and has a folder of their own, with their database and an encrypted file
for keys and calendar links. If RAMS cannot tell who is asking, it raises NotSignedIn. It never falls back to a shared place.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Callable, Dict, Generator, List, Optional

from dotenv import load_dotenv, set_key, unset_key

load_dotenv()
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent  # the project folder
ENV_FILE = BASE_DIR / ".env"
SHORTEST_SECRET = 32

_acting_as: ContextVar[Optional[str]] = ContextVar("student", default=None)
_find_student: Optional[Callable[[], Optional[str]]] = None
_writing = threading.Lock()


class NotSignedIn(RuntimeError):
    """Raised instead of guessing whose data to open."""


def is_website() -> bool:
    return os.getenv("RAMS_MODE", "").strip().lower() == "website"


# ── Who ─────────────────────────────────────────────────────────────────

def identify_with(find: Callable[[], Optional[str]]) -> None:
    """The user interface says how to look up who is signed in. Asked every time, so nothing can go stale."""
    global _find_student
    _find_student = find


def student_id(issuer: str, subject: str) -> str:
    """The same person at the same sign-in service always gets the same id. It says nothing about them."""
    return hashlib.sha256(f"{issuer}\n{subject}".encode()).hexdigest()[:32]


def current() -> str:
    """The student this code is running for. Always "" on someone's own computer."""
    if not is_website():
        return ""
    student = _acting_as.get() or (_find_student() if _find_student else None)
    if not student or not re.fullmatch(r"[0-9a-f]{32}", student):
        raise NotSignedIn("Sign in to use RAMS.")
    return student


@contextmanager
def acting_as(student: str) -> Generator[None, None, None]:
    """For background work, which has no signed-in browser behind it."""
    token = _acting_as.set(student or None)
    try:
        yield
    finally:
        _acting_as.reset(token)


# ── Where ───────────────────────────────────────────────────────────────

def _students_folder() -> Path:
    return Path(os.getenv("RAMS_DATA_DIR") or BASE_DIR / "data") / "students"


def folder() -> Path:
    path = _students_folder() / current()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def shared_folder() -> Path:
    """For what students on the website share on purpose. shared_teams.py checks who may open what is in it."""
    current()  # only for someone signed in
    if not is_website():
        raise ValueError("Sharing with other students needs the website version of RAMS.")
    path = _students_folder().parent / "teams"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def everyone() -> List[str]:
    """Every student with an account here, or the one student of this computer."""
    if not is_website():
        return [""]
    place = _students_folder()
    return sorted(p.name for p in place.iterdir() if (p / "rams.db").exists()) if place.exists() else []


def delete_account() -> None:
    """Removes the signed-in student's folder: database, keys and calendar links."""
    if not is_website():
        raise ValueError("There is no account on this computer.")
    shutil.rmtree(folder())


# ── Private values: AI keys and calendar links ──────────────────────────

def setup_problem() -> Optional[str]:
    """Why the website cannot keep private values safely yet, if so."""
    if is_website() and len(os.getenv("RAMS_SECRET", "")) < SHORTEST_SECRET:
        return f"RAMS_SECRET must be set to a random text of at least {SHORTEST_SECRET} characters."
    return None


def _cipher():
    problem = setup_problem()
    if problem:
        raise RuntimeError(problem)
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"private values\n" + os.environ["RAMS_SECRET"].encode()).digest()))


def _private() -> Dict[str, str]:
    from cryptography.fernet import InvalidToken
    file = folder() / "private"
    if not file.exists():
        return {}
    try:
        return json.loads(_cipher().decrypt(file.read_bytes()))
    except InvalidToken:
        logger.error("A student's private values cannot be opened. Was RAMS_SECRET changed?")
        return {}


def get_secret(name: str) -> str:
    """This student's own value. A key that belongs to the website itself is never handed out."""
    return _private().get(name, "") if is_website() else os.getenv(name, "")


def save_secret(name: str, value: str) -> None:
    """Keeps a value for next time, or forgets it when `value` is blank."""
    with _writing:
        if is_website():
            values = {k: v for k, v in {**_private(), name: value}.items() if v}
            file = folder() / "private"
            draft = file.with_suffix(".new")
            draft.touch(mode=0o600)
            draft.write_bytes(_cipher().encrypt(json.dumps(values).encode()))
            draft.replace(file)
        elif value:
            ENV_FILE.touch(mode=0o600, exist_ok=True)
            set_key(str(ENV_FILE), name, value)
            os.environ[name] = value
        else:
            if ENV_FILE.exists() and re.search(rf"^\s*(export\s+)?{re.escape(name)}\s*=", ENV_FILE.read_text(encoding="utf-8"), re.M):
                unset_key(str(ENV_FILE), name)
            os.environ.pop(name, None)


# ── Time zone ───────────────────────────────────────────────────────────

def save_timezone(name: Optional[str]) -> None:
    """Remembers the zone of the student's browser, because the website's own clock is somewhere else."""
    if name and name != timezone_name():
        (folder() / "timezone").write_text(name[:64], encoding="utf-8")


def timezone_name() -> str:
    if not is_website():
        return os.getenv("RAMS_TIMEZONE", "").strip()
    try:
        return (folder() / "timezone").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""
