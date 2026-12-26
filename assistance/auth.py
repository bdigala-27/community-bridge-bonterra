"""Trusted-launcher staff identity resolution."""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from assistance.db import db_connection, verify_schema_present
from assistance.errors import StartupError

Role = Literal["worker", "manager", "finance"]
ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
VALID_ROLES = frozenset({"worker", "manager", "finance"})


@dataclass(frozen=True)
class Actor:
    """Immutable authenticated staff member bound to one nonprofit and role."""

    id: str
    org_id: str
    role: Role


def read_staff_id_from_env() -> str:
    raw = os.environ.get("STAFF_ID")
    if raw is None or not raw.strip():
        raise StartupError("STAFF_ID environment variable is required.")
    staff_id = raw.strip()
    if not ID_PATTERN.match(staff_id):
        raise StartupError("STAFF_ID has an invalid format.")
    return staff_id


def resolve_actor_by_id(conn: sqlite3.Connection, staff_id: str) -> Actor:
    if not staff_id or not ID_PATTERN.match(staff_id):
        raise StartupError("STAFF_ID has an invalid format.")
    row = conn.execute(
        "SELECT org_id, id, role FROM staff WHERE id = ?",
        (staff_id,),
    ).fetchone()
    if row is None:
        raise StartupError("Unknown STAFF_ID.")
    role = str(row["role"])
    if role not in VALID_ROLES:
        raise StartupError("Invalid staff role configuration.")
    return Actor(id=str(row["id"]), org_id=str(row["org_id"]), role=role)  # type: ignore[arg-type]


def load_actor_from_env(db_path: Path) -> Actor:
    """Read STAFF_ID once from environment and verify against the existing database."""
    staff_id = read_staff_id_from_env()
    with db_connection(db_path) as conn:
        verify_schema_present(conn)
        return resolve_actor_by_id(conn, staff_id)
