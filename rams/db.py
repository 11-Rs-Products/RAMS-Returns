"""SQLite connections and schema setup. schema.sql is the only definition of the tables."""
from __future__ import annotations

import logging
import os
import sqlite3
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, Optional

from rams import accounts  # loads .env

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = accounts.BASE_DIR / os.getenv("DATABASE_PATH", "rams_returns.db")
DEFAULT_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def database() -> Path:
    """The signed-in student's own database on the website, otherwise the one on this computer."""
    return accounts.folder() / "rams.db" if accounts.is_website() else Path(DEFAULT_DB_PATH)


def get_connection(db_path: Optional[os.PathLike] = None) -> sqlite3.Connection:
    """A connection with name-based rows and foreign keys enforced."""
    conn = sqlite3.connect(str(db_path or database()), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def get_db(db_path: Optional[os.PathLike] = None) -> Generator[sqlite3.Connection, None, None]:
    """Commits on success, rolls back on any error, always closes."""
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _add_missing_columns(conn: sqlite3.Connection, schema: str) -> None:
    """
    Upgrades older databases in place. Compares every existing table with schema.sql and adds
    the columns it lacks, so a new column needs no hand-written migration. Never drops data.
    """
    reference = sqlite3.connect(":memory:")
    try:
        reference.executescript(schema)
        tables = [r[0] for r in reference.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%';")]
        for table in tables:
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table});")}
            if not existing:
                continue  # a new table; schema.sql creates it
            for _, name, kind, not_null, default, primary in reference.execute(f"PRAGMA table_info({table});"):
                if name in existing or primary:
                    continue
                # SQLite cannot add a NOT NULL column without a constant default.
                if not_null and (default is None or "(" in default):
                    default = "''" if kind == "TEXT" else "0"
                definition = f"{name} {kind}" + (" NOT NULL" if not_null else "") + (f" DEFAULT {default}" if default else "")
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {definition};")
                logger.info("Upgraded database: added %s.%s", table, name)
    finally:
        reference.close()


def init_db(schema_path: Optional[os.PathLike] = None, db_path: Optional[os.PathLike] = None) -> None:
    """Creates missing tables and columns. Safe to run on every start."""
    schema = Path(schema_path or DEFAULT_SCHEMA_PATH).read_text(encoding="utf-8")
    # Remember which schema this file was last brought up to, so normal starts do no work.
    version = zlib.crc32(schema.encode("utf-8")) & 0x7FFFFFFF
    with get_db(db_path) as conn:
        if conn.execute("PRAGMA user_version;").fetchone()[0] == version:
            return
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1;").fetchone():
            _add_missing_columns(conn, schema)
        conn.executescript(f"BEGIN;\n{schema}\nCOMMIT;")  # one transaction: faster, and never half-created
        conn.execute(f"PRAGMA user_version = {version};")
    logger.debug("Database ready")
