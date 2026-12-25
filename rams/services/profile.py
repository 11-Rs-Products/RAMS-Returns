"""The few facts eligibility, ranking and drafts depend on, editable as one form."""
from __future__ import annotations

from typing import Dict

from rams.services.memory import get_memories, set_fact

# field: (memory category, memory key)
FIELDS = {
    "name": ("profile", "name"),
    "education": ("profile", "education"),
    "location": ("profile", "current_location"),
    "skills": ("technology", "skills"),
    "interests": ("preference", "interests"),
    "experience": ("profile", "experience"),
}


def get_profile(db_path=None) -> Dict[str, str]:
    stored = {(m["category"], m["key"]): m["value"] for m in get_memories(db_path=db_path)}
    return {field: stored.get(where, "") for field, where in FIELDS.items()}


def save_profile(values: Dict[str, str], db_path=None) -> None:
    for field, value in values.items():
        category, key = FIELDS[field]
        set_fact(category, key, value or "", db_path=db_path)
