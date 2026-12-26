"""SQLite connection management, path resolution, and schema helpers."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from assistance.errors import AppError, StartupError

MIN_SQLITE_VERSION = (3, 37, 0)
DEFAULT_BUSY_TIMEOUT_MS = 5000
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / ".data" / "assistance.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def ensure_sqlite_version() -> None:
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        raise StartupError(
            f"SQLite >= 3.37.0 is required for STRICT tables; found {sqlite3.sqlite_version}."
        )


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        raw = str(db_path).strip()
        if not raw:
            raise StartupError("DB_PATH must not be empty.")
        return Path(raw).expanduser().resolve()
    env_value = os.environ.get("DB_PATH")
    if env_value is not None:
        raw = env_value.strip()
        if not raw:
            raise StartupError("DB_PATH must not be empty.")
        return Path(raw).expanduser().resolve()
    return DEFAULT_DB_PATH.resolve()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def is_busy_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def open_existing_connection(
    db_path: Path,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> sqlite3.Connection:
    """Open an existing database in read-write mode without creating a new file."""
    ensure_sqlite_version()
    resolved = db_path.resolve()
    if not resolved.is_file():
        raise StartupError(
            f"Database file not found at '{resolved}'. Run 'python -m assistance.reset' first."
        )
    uri = f"{resolved.as_uri()}?mode=rw"
    try:
        conn = sqlite3.connect(
            uri,
            uri=True,
            timeout=busy_timeout_ms / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
    except sqlite3.OperationalError as exc:
        raise StartupError(f"Unable to open database '{resolved}': {exc}") from exc

    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    return conn


@contextmanager
def db_connection(
    db_path: Path,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> Iterator[sqlite3.Connection]:
    """Open one scoped connection for an operation and guarantee closure."""
    conn = open_existing_connection(db_path, busy_timeout_ms=busy_timeout_ms)
    try:
        yield conn
    finally:
        conn.close()


def rollback_quietly(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Acquire the writer lock before reading state and commit before returning."""
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield
        conn.execute("COMMIT")
    except sqlite3.OperationalError as exc:
        if is_busy_error(exc):
            raise AppError("BUSY", "Database is busy. Please retry.", retryable=True) from exc
        raise
    finally:
        rollback_quietly(conn)  # No-op after successful commit.


def load_schema_statements() -> list[str]:
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    return [stmt.strip() for stmt in text.split(";") if stmt.strip()]


def verify_schema_present(conn: sqlite3.Connection) -> None:
    required = {"nonprofits", "staff", "participants", "funds", "requests"}
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN (?, ?, ?, ?, ?)",
        tuple(sorted(required)),
    ).fetchall()
    present = {row["name"] for row in rows}
    if present != required:
        raise StartupError(
            "Database schema is incomplete. Run 'python -m assistance.reset' to initialize fixtures."
        )
