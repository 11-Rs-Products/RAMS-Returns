"""Chat history storage."""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from rams.db import get_db


def save_message(conversation_id: str, role: str, content: str, db_path: Optional[os.PathLike] = None) -> int:
    with get_db(db_path) as conn:
        return conn.execute("INSERT INTO messages (conversation_id, role, content) VALUES (?, ?, ?);",
                            (conversation_id, role, content)).lastrowid


def load_messages(conversation_id: str, limit: Optional[int] = None, db_path: Optional[os.PathLike] = None) -> List[Dict[str, Any]]:
    """The conversation in order; with `limit`, only the most recent messages."""
    with get_db(db_path) as conn:
        rows = conn.execute(
            "SELECT id, conversation_id, role, content, created_at FROM messages "
            "WHERE conversation_id = ? ORDER BY id DESC LIMIT ?;", (conversation_id, limit or -1)).fetchall()
    return [dict(r) for r in reversed(rows)]


def load_all_conversations(db_path: Optional[os.PathLike] = None) -> List[Dict[str, Any]]:
    """Newest first, titled by the student's first message."""
    with get_db(db_path) as conn:
        rows = conn.execute(
            """SELECT conversation_id, COUNT(*) AS message_count, MAX(created_at) AS last_message_at,
                      (SELECT content FROM messages f WHERE f.conversation_id = m.conversation_id
                       AND f.role = 'user' ORDER BY f.id LIMIT 1) AS title
               FROM messages m GROUP BY conversation_id ORDER BY MAX(id) DESC;""").fetchall()
    return [{**dict(r), "title": " ".join((r["title"] or "Conversation").split())[:60]} for r in rows]


def delete_conversation(conversation_id: str, db_path: Optional[os.PathLike] = None) -> int:
    with get_db(db_path) as conn:
        return conn.execute("DELETE FROM messages WHERE conversation_id = ?;", (conversation_id,)).rowcount
