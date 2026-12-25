"""Long-term facts about the student: deduplicated, confidence-scored and audited."""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Optional

from rams.db import get_db

_STOP_WORDS = set("a an and are as at be by can do does for from have how i in is it me my of on or please "
                  "should tell that the this to was what when where which who why will with you your".split())

# Similarity threshold: if new value is this close to existing, skip update
VALUE_SIMILARITY_THRESHOLD = 0.85

# Canonical key synonym map — LLMs use varying names for the same concept.
# Any variant key maps to its canonical form before DB lookup/insert.
KEY_SYNONYMS: dict[str, str] = {
    # technology
    "lang": "language",
    "programming_language": "language",
    "coding_language": "language",
    "backend_language": "language",
    "primary_language": "language",
    "lib": "library",
    "library_used": "library",
    "main_library": "library",
    "framework_used": "framework",
    "main_framework": "framework",
    "db": "database",
    "db_used": "database",
    # project
    "project": "project_name",
    "project_title": "project_name",
    "app_name": "project_name",
    "app": "project_name",
    "name_of_project": "project_name",
    # problem
    "problem": "current_problem",
    "issue": "current_problem",
    "main_problem": "current_problem",
    "bottleneck": "current_problem",
    "blocked_on": "current_problem",
    # profile
    "user_name": "name",
    "full_name": "name",
    "user_age": "age",
    "location": "current_location",
    "city": "current_location",
    "home": "hometown",
    "home_city": "hometown",
    "college": "education",
    "school": "education",
    "university": "education",
}


def _values_are_equivalent(a: str, b: str) -> bool:
    """
    Simple similarity check to avoid re-saving nearly identical values.
    Uses normalised token overlap (Jaccard-like).
    """
    a_tokens = set(a.lower().split())
    b_tokens = set(b.lower().split())
    if not a_tokens or not b_tokens:
        return a.strip().lower() == b.strip().lower()
    intersection = len(a_tokens & b_tokens)
    union = len(a_tokens | b_tokens)
    return (intersection / union) >= VALUE_SIMILARITY_THRESHOLD


def _is_question(value: str) -> bool:
    """Heuristic to filter out questions being saved as facts."""
    stripped = value.strip()
    return stripped.endswith("?") or stripped.lower().startswith(("what", "how", "why", "when", "where", "which", "who", "is ", "are ", "can ", "do ", "does "))


def upsert_memory(
    category: str,
    key: str,
    value: str,
    confidence: float = 1.0,
    source_message_id: Optional[int] = None,
    db_path: Optional[os.PathLike] = None,
) -> dict:
    """
    Inserts or updates a memory with deduplication and conflict tracking.
    Returns a dict: {id, category, key, value, change_type, was_updated}.

    Logic:
    - Normalise key via KEY_SYNONYMS before any lookup.
    - If the same value already exists anywhere in the same category → skip (cross-key dedup).
    - If (category, key) doesn't exist → INSERT as 'new'.
    - If existing value is equivalent to new value → skip (no-op).
    - If low-confidence (< 0.6) and values differ → mark 'conflict', don't overwrite.
    - Otherwise → UPDATE as 'update', write old value to memory_history.
    """
    # Reject questions masquerading as facts
    if _is_question(value):
        return {"id": None, "category": category, "key": key, "value": value, "change_type": "skipped", "was_updated": False}

    # Normalise key using synonym table
    key = KEY_SYNONYMS.get(key, key)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    confidence = max(0.0, min(1.0, confidence))

    with get_db(db_path) as conn:
        # Cross-key deduplication: if an equivalent value already exists anywhere
        # in this category (even under a different key), skip to avoid duplicates
        # caused by LLM key-name variation between calls.
        existing_in_cat = conn.execute(
            "SELECT id, key, value FROM memories WHERE category = ? AND key != ?;",
            (category, key),
        ).fetchall()
        for ex in existing_in_cat:
            if _values_are_equivalent(ex["value"], value):
                return {
                    "id": ex["id"], "category": category, "key": ex["key"],
                    "value": ex["value"], "change_type": "no_change", "was_updated": False,
                }

        cursor = conn.execute(
            "SELECT id, value, confidence FROM memories WHERE category = ? AND key = ? LIMIT 1;",
            (category, key),
        )
        row = cursor.fetchone()

        if row is None:
            # New fact
            insert_cur = conn.execute(
                """
                INSERT INTO memories (category, key, value, confidence, change_type, source_message_id)
                VALUES (?, ?, ?, ?, 'new', ?);
                """,
                (category, key, value, confidence, source_message_id),
            )
            mem_id = insert_cur.lastrowid
            # Audit log entry for new records
            conn.execute(
                "INSERT INTO memory_history (memory_id, old_value, new_value, change_type, source_message_id, changed_at) VALUES (?, '', ?, 'new', ?, ?);",
                (mem_id, value, source_message_id, now),
            )
            return {"id": mem_id, "category": category, "key": key, "value": value, "change_type": "new", "was_updated": False}

        mem_id = row["id"]
        old_value = row["value"]

        # Identical or nearly identical value → skip
        if _values_are_equivalent(old_value, value):
            return {"id": mem_id, "category": category, "key": key, "value": old_value, "change_type": "no_change", "was_updated": False}

        # Low-confidence contradicting fact → mark conflict, don't overwrite
        if confidence < 0.6:
            conn.execute(
                "UPDATE memories SET change_type = 'conflict', updated_at = ? WHERE id = ?;",
                (now, mem_id),
            )
            conn.execute(
                "INSERT INTO memory_history (memory_id, old_value, new_value, change_type, source_message_id, changed_at) VALUES (?, ?, ?, 'conflict', ?, ?);",
                (mem_id, old_value, value, source_message_id, now),
            )
            return {"id": mem_id, "category": category, "key": key, "value": old_value, "change_type": "conflict", "was_updated": False}

        # High-confidence different value → update
        conn.execute(
            "UPDATE memories SET value = ?, confidence = ?, change_type = 'update', source_message_id = COALESCE(?, source_message_id), updated_at = ? WHERE id = ?;",
            (value, confidence, source_message_id, now, mem_id),
        )
        conn.execute(
            "INSERT INTO memory_history (memory_id, old_value, new_value, change_type, source_message_id, changed_at) VALUES (?, ?, ?, 'update', ?, ?);",
            (mem_id, old_value, value, source_message_id, now),
        )
        return {"id": mem_id, "category": category, "key": key, "value": value, "change_type": "update", "was_updated": True}


def get_memories(
    category: Optional[str] = None,
    search: Optional[str] = None,
    db_path: Optional[os.PathLike] = None,
) -> list:
    """
    Fetches stored memories. Optionally filter by category or search term (key/value substring).
    """
    with get_db(db_path) as conn:
        base = "SELECT id, category, key, value, confidence, change_type, source_message_id, created_at, updated_at FROM memories"
        clauses, params = [], []

        if category:
            clauses.append("category = ?")
            params.append(category)
        if search:
            clauses.append("(LOWER(key) LIKE ? OR LOWER(value) LIKE ?)")
            term = f"%{search.lower()}%"
            params.extend([term, term])

        sql = base + (f" WHERE {' AND '.join(clauses)}" if clauses else "") + " ORDER BY category, key;"
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _keywords(text: str) -> set:
    return {w for w in re.findall(r"[a-z0-9+#]{2,}", text.lower()) if w not in _STOP_WORDS}


def search_memories_for_context(query: str, limit: int = 8, db_path: Optional[os.PathLike] = None) -> list:
    """Memories sharing the most words with the query, newest first on a tie."""
    words = _keywords(query)
    memories = sorted(get_memories(db_path=db_path), key=lambda m: m["updated_at"], reverse=True)
    if not words:
        return memories[:limit]

    def hits(memory: dict) -> int:
        text = f"{memory['key'].replace('_', ' ')} {memory['value']}".lower()
        return sum(w in text for w in words)
    scored = [(hits(m), m) for m in memories]
    return [m for n, m in sorted(scored, key=lambda p: -p[0]) if n][:limit]


def get_memory_history(memory_id: int, db_path: Optional[os.PathLike] = None) -> list:
    """Returns the audit history for a specific memory record."""
    with get_db(db_path) as conn:
        cursor = conn.execute(
            "SELECT id, old_value, new_value, change_type, changed_at FROM memory_history WHERE memory_id = ? ORDER BY id DESC, changed_at DESC;",
            (memory_id,),
        )
        return [dict(row) for row in cursor.fetchall()]


def update_memory_manual(
    memory_id: int,
    category: str,
    key: str,
    value: str,
    confidence: float = 1.0,
    db_path: Optional[os.PathLike] = None,
) -> bool:
    """Manually updates an existing memory by ID, logging the change to memory_history."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with get_db(db_path) as conn:
        row = conn.execute("SELECT id, value FROM memories WHERE id = ?;", (memory_id,)).fetchone()
        if not row:
            return False
        old_val = row["value"]

        conn.execute(
            """
            UPDATE memories
            SET category = ?, key = ?, value = ?, confidence = ?, change_type = 'update', updated_at = ?
            WHERE id = ?;
            """,
            (category.strip().lower(), key.strip().lower(), value.strip(), confidence, now, memory_id),
        )

        if old_val != value.strip():
            conn.execute(
                """
                INSERT INTO memory_history (memory_id, old_value, new_value, change_type, changed_at)
                VALUES (?, ?, ?, 'update', ?);
                """,
                (memory_id, old_val, value.strip(), now),
            )
        return True


def delete_memory(memory_id: int, db_path: Optional[os.PathLike] = None) -> bool:
    """Deletes a memory by id (cascades to memory_history)."""
    with get_db(db_path) as conn:
        cur = conn.execute("DELETE FROM memories WHERE id = ?;", (memory_id,))
        return cur.rowcount > 0


def pending_conflicts(db_path: Optional[os.PathLike] = None) -> list:
    """Memories RAMS was unsure about, each with the value it heard but did not save."""
    with get_db(db_path) as conn:
        return [dict(r) for r in conn.execute(
            """SELECT m.*, (SELECT new_value FROM memory_history h WHERE h.memory_id = m.id AND h.change_type = 'conflict'
                            ORDER BY h.id DESC LIMIT 1) AS proposed_value
               FROM memories m WHERE m.change_type = 'conflict' ORDER BY m.id;""")]


def resolve_conflict(memory_id: int, accept_new: bool, db_path: Optional[os.PathLike] = None) -> None:
    conflict = next((c for c in pending_conflicts(db_path) if c["id"] == memory_id), None)
    if not conflict:
        raise ValueError("This was already resolved.")
    value = conflict["proposed_value"] if accept_new and conflict["proposed_value"] else conflict["value"]
    update_memory_manual(memory_id, conflict["category"], conflict["key"], value, 1.0, db_path=db_path)


def set_fact(category: str, key: str, value: str, db_path: Optional[os.PathLike] = None) -> None:
    """Stores exactly what the student typed; an empty value deletes the fact."""
    value = value.strip()
    existing = next((m for m in get_memories(category=category, db_path=db_path) if m["key"] == key), None)
    if existing and not value:
        delete_memory(existing["id"], db_path=db_path)
    elif existing and existing["value"] != value:
        update_memory_manual(existing["id"], category, key, value, 1.0, db_path=db_path)
    elif existing:
        with get_db(db_path) as conn:  # unchanged, but the student just confirmed it
            conn.execute("UPDATE memories SET confidence = 1.0, change_type = 'update', updated_at = ? WHERE id = ?;",
                         (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), existing["id"]))
    elif value:
        with get_db(db_path) as conn:
            conn.execute("INSERT INTO memories (category, key, value, confidence) VALUES (?, ?, ?, 1.0);", (category, key, value))
