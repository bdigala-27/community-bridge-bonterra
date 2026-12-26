"""Explicit database initialization and synthetic fixture reset."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from assistance.db import (
    DEFAULT_BUSY_TIMEOUT_MS,
    ensure_sqlite_version,
    load_schema_statements,
    resolve_db_path,
    rollback_quietly,
)
from assistance.errors import StartupError

FIXTURE_NONPROFITS = (
    ("cb", "Community Bridge"),
    ("ra", "River Aid"),
)

FIXTURE_STAFF = (
    ("cb", "cb_worker", "worker"),
    ("cb", "cb_manager", "manager"),
    ("cb", "cb_finance", "finance"),
    ("ra", "ra_worker", "worker"),
    ("ra", "ra_manager", "manager"),
    ("ra", "ra_finance", "finance"),
)

FIXTURE_PARTICIPANTS = (
    ("cb", "cb_p1", "John"),
    ("cb", "cb_p2", "Alice"),
    ("cb", "cb_p3", "David"),
    ("ra", "ra_p1", "Maya"),
    ("ra", "ra_p2", "Sam"),
)

FIXTURE_FUNDS = (
    ("cb", "cb_rent", "Emergency Rent Fund", 1_000_000),
    ("ra", "ra_rent", "Emergency Rent Fund", 50_000),
)

DROP_ORDER = ("requests", "funds", "participants", "staff", "nonprofits")


def reset_database(db_path: Path | None = None) -> Path:
    """Destructively reset the dedicated fixture database to canonical seed data."""
    ensure_sqlite_version()
    resolved = resolve_db_path(db_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(
        str(resolved),
        timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000.0,
        isolation_level=None,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN IMMEDIATE")
        for table in DROP_ORDER:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        for statement in load_schema_statements():
            conn.execute(statement)

        conn.executemany(
            "INSERT INTO nonprofits (id, name) VALUES (?, ?)",
            FIXTURE_NONPROFITS,
        )
        conn.executemany(
            "INSERT INTO staff (org_id, id, role) VALUES (?, ?, ?)",
            FIXTURE_STAFF,
        )
        conn.executemany(
            "INSERT INTO participants (org_id, id, name) VALUES (?, ?, ?)",
            FIXTURE_PARTICIPANTS,
        )
        conn.executemany(
            "INSERT INTO funds (org_id, id, name, allocation_cents) VALUES (?, ?, ?, ?)",
            FIXTURE_FUNDS,
        )
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise StartupError("Fixture foreign key check failed.")
        conn.execute("COMMIT")
        conn.execute("PRAGMA foreign_keys = ON")
    except Exception:
        rollback_quietly(conn)
        raise
    finally:
        conn.close()
    return resolved


def main() -> int:
    try:
        path = reset_database()
    except Exception as exc:
        print(f"Reset failed: {exc}", file=sys.stderr)
        return 1
    print(f"Reset complete: {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
