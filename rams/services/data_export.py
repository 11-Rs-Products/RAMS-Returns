"""Everything RAMS stores about the student: export it or erase it."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import List

from rams.db import get_db


def _tables(conn) -> List[str]:
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name;")]


def export_json(db_path=None) -> str:
    with get_db(db_path) as conn:
        data = {t: [dict(r) for r in conn.execute(f"SELECT * FROM {t};")] for t in _tables(conn)}
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return json.dumps({"exported_at": stamp, "data": data}, indent=2, ensure_ascii=False)


def erase_everything(db_path=None) -> None:
    """Permanently deletes every row in every table."""
    with get_db(db_path) as conn:
        conn.execute("PRAGMA defer_foreign_keys = ON;")
        for table in _tables(conn):
            conn.execute(f"DELETE FROM {table};")
