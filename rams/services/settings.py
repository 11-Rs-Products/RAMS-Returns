"""Saved app preferences. API keys are never stored here; see accounts.py."""
from __future__ import annotations

import json
import os
from typing import Any, Dict

from rams.db import get_db

DEFAULTS: Dict[str, Any] = {
    "provider": os.getenv("RAMS_LLM_PROVIDER", "gemini").strip().lower(),
    "model": "",  # blank means the provider's default
    "use_memory": True,
    "learn_memories": True,
    "use_tools": True,
    "reminders": True,
    "reminder_minutes": 10,
    "phone_names": True,  # show task names in phone reminders
    "read_aloud": False,  # speak the answers in chat
    "use_pace": False,  # plan with the student's real pace instead of their estimates
    # How the student studies; see habits.py.
    "study_start": "07:00",
    "study_end": "23:00",
    "study_hours": 8.0,
    "session_minutes": 90,
    "break_minutes": 15,
    "days_off": [],
    "setup_step": 0,  # first-time setup: 0 not begun, 1 to 3 under way, 4 finished or skipped
    "hide_setup": False,
}


def get_settings(db_path=None) -> Dict[str, Any]:
    with get_db(db_path) as conn:
        saved = {r["key"]: json.loads(r["value_json"]) for r in conn.execute("SELECT key, value_json FROM app_settings;")}
    settings = {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}
    if settings["provider"] not in ("gemini", "nvidia"):
        settings["provider"] = "gemini"
    return settings


def save_settings(changes: Dict[str, Any], db_path=None) -> None:
    unknown = set(changes) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"Unknown setting: {', '.join(sorted(unknown))}.")
    with get_db(db_path) as conn:
        conn.executemany("INSERT INTO app_settings (key, value_json) VALUES (?, ?) "
                         "ON CONFLICT (key) DO UPDATE SET value_json = excluded.value_json;",
                         [(k, json.dumps(v)) for k, v in changes.items()])
