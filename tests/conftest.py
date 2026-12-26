"""Shared fixtures and independent SQL inspection helpers for tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from assistance.auth import Actor, resolve_actor_by_id
from assistance.contracts import ByRequestInput, CreateRequestInput
from assistance.reset import reset_database
from assistance.service import approve_request, record_payment, reject_request, create_request


@pytest.fixture
def fresh_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "assistance.db"
    reset_database(db_path)
    return db_path


def load_actor(db_path: Path, staff_id: str) -> Actor:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        return resolve_actor_by_id(conn, staff_id)
    finally:
        conn.close()


@pytest.fixture
def actors(fresh_db: Path) -> dict[str, Actor]:
    ids = ("cb_worker", "cb_manager", "cb_finance", "ra_worker", "ra_manager", "ra_finance")
    return {sid: load_actor(fresh_db, sid) for sid in ids}


def raw_summary(db_path: Path, org_id: str, fund_id: str) -> tuple[int, int, int]:
    """Independent SQL check returning (committed_cents, paid_cents, available_cents)."""
    conn = sqlite3.connect(str(db_path))
    try:
        alloc = conn.execute(
            "SELECT allocation_cents FROM funds WHERE org_id = ? AND id = ?",
            (org_id, fund_id),
        ).fetchone()
        assert alloc is not None, f"Fund {org_id}/{fund_id} missing"
        committed = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM requests "
            "WHERE org_id = ? AND fund_id = ? AND status = 'Approved'",
            (org_id, fund_id),
        ).fetchone()[0]
        paid = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM requests "
            "WHERE org_id = ? AND fund_id = ? AND status = 'Paid'",
            (org_id, fund_id),
        ).fetchone()[0]
        return int(committed), int(paid), int(alloc[0]) - int(committed) - int(paid)
    finally:
        conn.close()


def raw_request_row(db_path: Path, org_id: str, request_id: str) -> dict[str, Any] | None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT * FROM requests WHERE org_id = ? AND id = ?",
            (org_id, request_id),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def snapshot_db(db_path: Path) -> dict[str, Any]:
    """Capture every row of every table and both fund summaries for no-op assertions."""
    conn = sqlite3.connect(str(db_path))
    try:
        tables = {}
        for table, order_by in (
            ("nonprofits", "id"),
            ("staff", "org_id, id"),
            ("participants", "org_id, id"),
            ("funds", "org_id, id"),
            ("requests", "org_id, id"),
        ):
            tables[table] = conn.execute(
                f"SELECT * FROM {table} ORDER BY {order_by}"
            ).fetchall()
    finally:
        conn.close()
    return {
        "tables": tables,
        "cb_rent": raw_summary(db_path, "cb", "cb_rent"),
        "ra_rent": raw_summary(db_path, "ra", "ra_rent"),
    }


def stage_request(
    db_path: Path,
    actors: dict[str, Actor],
    org: str,
    status: str,
    *,
    amount_cents: int = 10_000,
    client_key: str = "stage-key-1",
    participant_id: str | None = None,
    fund_id: str | None = None,
    purpose: str = "Emergency rent",
) -> str:
    pid = participant_id or f"{org}_p1"
    fid = fund_id or f"{org}_rent"
    req = create_request(
        db_path,
        actors[f"{org}_worker"],
        CreateRequestInput(
            participant_id=pid,
            fund_id=fid,
            purpose=purpose,
            amount_cents=amount_cents,
            client_key=client_key,
        ),
    )
    if status == "Pending":
        return req.id
    if status == "Approved":
        approve_request(db_path, actors[f"{org}_manager"], ByRequestInput(request_id=req.id))
        return req.id
    if status == "Rejected":
        reject_request(db_path, actors[f"{org}_manager"], ByRequestInput(request_id=req.id))
        return req.id
    if status == "Paid":
        approve_request(db_path, actors[f"{org}_manager"], ByRequestInput(request_id=req.id))
        record_payment(db_path, actors[f"{org}_finance"], ByRequestInput(request_id=req.id))
        return req.id
    raise ValueError(f"Unsupported status: {status}")
