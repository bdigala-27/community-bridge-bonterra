"""R1 access control, nonprofit isolation, DB FK checks, and startup auth tests."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from assistance.auth import Actor
from assistance.contracts import (
    ByRequestInput,
    CreateRequestInput,
    EmptyInput,
    GetFundSummaryInput,
    ListRequestsInput,
)
from assistance.errors import AppError
from assistance.reset import reset_database
from assistance.service import (
    approve_request,
    create_request,
    get_fund_summary,
    get_request,
    list_funds,
    list_participants,
    list_requests,
    record_payment,
    reject_request,
)
from tests.conftest import snapshot_db, stage_request

READ_TOOLS = {
    "list_participants",
    "list_funds",
    "get_request",
    "list_requests",
    "get_fund_summary",
}
ALLOWED_BY_ROLE = {
    "worker": READ_TOOLS | {"create_request"},
    "manager": READ_TOOLS | {"approve_request", "reject_request"},
    "finance": READ_TOOLS | {"record_payment"},
}
ALL_TOOLS = sorted(READ_TOOLS | {"create_request", "approve_request", "reject_request", "record_payment"})


def _invoke_tool(
    db_path: Path,
    actor: Actor,
    tool: str,
    *,
    org: str,
    pending_id: str,
    approved_id: str,
    key_counter: int,
) -> Any:
    if tool == "list_participants":
        return list_participants(db_path, actor, EmptyInput())
    if tool == "list_funds":
        return list_funds(db_path, actor, EmptyInput())
    if tool == "get_request":
        return get_request(db_path, actor, ByRequestInput(request_id=pending_id))
    if tool == "list_requests":
        return list_requests(db_path, actor, ListRequestsInput())
    if tool == "get_fund_summary":
        return get_fund_summary(db_path, actor, GetFundSummaryInput(fund_id=f"{org}_rent"))
    if tool == "create_request":
        return create_request(
            db_path,
            actor,
            CreateRequestInput(
                participant_id=f"{org}_p1",
                fund_id=f"{org}_rent",
                purpose="Access matrix test",
                amount_cents=1_000,
                client_key=f"acl-{org}-{actor.role}-{key_counter}",
            ),
        )
    if tool == "approve_request":
        return approve_request(db_path, actor, ByRequestInput(request_id=pending_id))
    if tool == "reject_request":
        return reject_request(db_path, actor, ByRequestInput(request_id=pending_id))
    if tool == "record_payment":
        return record_payment(db_path, actor, ByRequestInput(request_id=approved_id))
    raise AssertionError(f"Unexpected tool: {tool}")


@pytest.mark.parametrize("org", ["cb", "ra"])
@pytest.mark.parametrize("role", ["worker", "manager", "finance"])
@pytest.mark.parametrize("tool", ALL_TOOLS)
def test_role_tool_permission_matrix(
    fresh_db: Path,
    actors: dict[str, Actor],
    org: str,
    role: str,
    tool: str,
) -> None:
    pending_id = stage_request(fresh_db, actors, org, "Pending", amount_cents=5_000, client_key="p-1")
    approved_id = stage_request(fresh_db, actors, org, "Approved", amount_cents=5_000, client_key="a-1")
    actor = actors[f"{org}_{role}"]
    before = snapshot_db(fresh_db)

    if tool in ALLOWED_BY_ROLE[role]:
        result = _invoke_tool(
            fresh_db,
            actor,
            tool,
            org=org,
            pending_id=pending_id,
            approved_id=approved_id,
            key_counter=1,
        )
        assert result is not None
    else:
        with pytest.raises(AppError) as exc_info:
            _invoke_tool(
                fresh_db,
                actor,
                tool,
                org=org,
                pending_id=pending_id,
                approved_id=approved_id,
                key_counter=1,
            )
        assert exc_info.value.code == "FORBIDDEN"
        assert exc_info.value.retryable is False
        assert snapshot_db(fresh_db) == before


def test_role_check_precedes_lookup(fresh_db: Path, actors: dict[str, Actor]) -> None:
    with pytest.raises(AppError) as exc_info:
        create_request(
            fresh_db,
            actors["cb_manager"],
            CreateRequestInput(
                participant_id="does_not_exist",
                fund_id="does_not_exist",
                purpose="Unauthorized create",
                amount_cents=100,
                client_key="k-role-first-1",
            ),
        )
    assert exc_info.value.code == "FORBIDDEN"

    for bad_actor, fn in (
        (actors["cb_worker"], approve_request),
        (actors["cb_finance"], approve_request),
        (actors["cb_worker"], reject_request),
        (actors["cb_finance"], reject_request),
        (actors["cb_worker"], record_payment),
        (actors["cb_manager"], record_payment),
    ):
        with pytest.raises(AppError) as exc_info:
            fn(fresh_db, bad_actor, ByRequestInput(request_id="nonexistent-req-id"))
        assert exc_info.value.code == "FORBIDDEN"


def _capture_error(fn: Any) -> dict[str, Any]:
    with pytest.raises(AppError) as exc_info:
        fn()
    return exc_info.value.to_payload()


@pytest.mark.parametrize(("local_org", "foreign_org"), [("cb", "ra"), ("ra", "cb")])
def test_nonprofit_isolation_matches_missing_errors(
    fresh_db: Path,
    actors: dict[str, Actor],
    local_org: str,
    foreign_org: str,
) -> None:
    local_pending = stage_request(
        fresh_db, actors, local_org, "Pending", amount_cents=2_000, client_key="iso-local-p"
    )
    foreign_pending = stage_request(
        fresh_db, actors, foreign_org, "Pending", amount_cents=2_000, client_key="iso-foreign-p"
    )
    foreign_approved = stage_request(
        fresh_db, actors, foreign_org, "Approved", amount_cents=3_000, client_key="iso-foreign-a"
    )
    before = snapshot_db(fresh_db)

    missing_p_err = _capture_error(
        lambda: create_request(
            fresh_db,
            actors[f"{local_org}_worker"],
            CreateRequestInput(
                participant_id="missing_p",
                fund_id=f"{local_org}_rent",
                purpose="Missing participant",
                amount_cents=1_000,
                client_key="iso-miss-p",
            ),
        )
    )
    foreign_p_err = _capture_error(
        lambda: create_request(
            fresh_db,
            actors[f"{local_org}_worker"],
            CreateRequestInput(
                participant_id=f"{foreign_org}_p1",
                fund_id=f"{local_org}_rent",
                purpose="Foreign participant",
                amount_cents=1_000,
                client_key="iso-for-p",
            ),
        )
    )
    assert foreign_p_err == missing_p_err
    assert foreign_p_err["error"]["code"] == "NOT_FOUND"

    missing_f_err = _capture_error(
        lambda: create_request(
            fresh_db,
            actors[f"{local_org}_worker"],
            CreateRequestInput(
                participant_id=f"{local_org}_p1",
                fund_id="missing_f",
                purpose="Missing fund",
                amount_cents=1_000,
                client_key="iso-miss-f",
            ),
        )
    )
    foreign_f_err = _capture_error(
        lambda: create_request(
            fresh_db,
            actors[f"{local_org}_worker"],
            CreateRequestInput(
                participant_id=f"{local_org}_p1",
                fund_id=f"{foreign_org}_rent",
                purpose="Foreign fund",
                amount_cents=1_000,
                client_key="iso-for-f",
            ),
        )
    )
    assert foreign_f_err == missing_f_err
    assert foreign_f_err["error"]["code"] == "NOT_FOUND"

    assert _capture_error(
        lambda: get_fund_summary(
            fresh_db, actors[f"{local_org}_worker"], GetFundSummaryInput(fund_id=f"{foreign_org}_rent")
        )
    ) == _capture_error(
        lambda: get_fund_summary(
            fresh_db, actors[f"{local_org}_worker"], GetFundSummaryInput(fund_id="missing_f")
        )
    )

    for role, fn, target in (
        ("worker", get_request, foreign_pending),
        ("manager", approve_request, foreign_pending),
        ("manager", reject_request, foreign_pending),
        ("finance", record_payment, foreign_approved),
    ):
        assert _capture_error(
            lambda fn=fn, role=role, target=target: fn(
                fresh_db, actors[f"{local_org}_{role}"], ByRequestInput(request_id=target)
            )
        ) == _capture_error(
            lambda fn=fn, role=role: fn(
                fresh_db, actors[f"{local_org}_{role}"], ByRequestInput(request_id="missing_req")
            )
        )

    assert snapshot_db(fresh_db) == before

    # Lists never leak foreign records and are sorted by ID.
    ps = list_participants(fresh_db, actors[f"{local_org}_worker"], EmptyInput()).participants
    assert all(p.id.startswith(f"{local_org}_") for p in ps)
    assert [p.id for p in ps] == sorted(p.id for p in ps)

    fs = list_funds(fresh_db, actors[f"{local_org}_manager"], EmptyInput()).funds
    assert [f.id for f in fs] == [f"{local_org}_rent"]

    all_reqs = list_requests(fresh_db, actors[f"{local_org}_finance"], ListRequestsInput()).requests
    assert [r.id for r in all_reqs] == [local_pending]

    paid_reqs = list_requests(
        fresh_db, actors[f"{local_org}_finance"], ListRequestsInput(status="Paid")
    ).requests
    assert paid_reqs == []


def test_db_rejects_cross_org_foreign_keys(fresh_db: Path) -> None:
    conn = sqlite3.connect(str(fresh_db))
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        # Valid local staff (cb_worker) and local fund (cb_rent), foreign participant (ra_p1).
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO requests (
                    org_id, id, participant_id, fund_id, purpose,
                    amount_cents, status, client_key, created_by, created_at
                ) VALUES ('cb', 'bad-fk-1', 'ra_p1', 'cb_rent', 'Test', 100, 'Pending', 'k1', 'cb_worker', '2026-12-26T00:00:00Z')
                """
            )
        # Valid local staff (cb_worker) and local participant (cb_p1), foreign fund (ra_rent).
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO requests (
                    org_id, id, participant_id, fund_id, purpose,
                    amount_cents, status, client_key, created_by, created_at
                ) VALUES ('cb', 'bad-fk-2', 'cb_p1', 'ra_rent', 'Test', 100, 'Pending', 'k2', 'cb_worker', '2026-12-26T00:00:00Z')
                """
            )
    finally:
        conn.close()


def test_repeat_reset_is_idempotent_and_persistence_holds(fresh_db: Path, actors: dict[str, Actor]) -> None:
    req_id = stage_request(fresh_db, actors, "cb", "Paid", amount_cents=30_000, client_key="persist-1")
    # Re-open without reset and confirm Paid persists.
    reloaded = get_request(fresh_db, actors["cb_manager"], ByRequestInput(request_id=req_id))
    assert reloaded.status == "Paid"

    # Repeat reset twice -> stable fixture counts and zero requests.
    reset_database(fresh_db)
    reset_database(fresh_db)
    conn = sqlite3.connect(str(fresh_db))
    try:
        assert conn.execute("SELECT COUNT(*) FROM nonprofits").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM staff").fetchone()[0] == 6
        assert conn.execute("SELECT COUNT(*) FROM participants").fetchone()[0] == 5
        assert conn.execute("SELECT COUNT(*) FROM funds").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    finally:
        conn.close()


@pytest.mark.parametrize("staff_id", [None, "", "   ", "unknown_staff", "bad id!"])
def test_server_exits_nonzero_on_bad_staff_id(fresh_db: Path, staff_id: str | None) -> None:
    env = os.environ.copy()
    env["DB_PATH"] = str(fresh_db)
    if staff_id is None:
        env.pop("STAFF_ID", None)
    else:
        env["STAFF_ID"] = staff_id
    proc = subprocess.run(
        [sys.executable, "-m", "assistance.server"],
        env=env,
        input="",
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "STAFF_ID" in proc.stderr or "Unknown" in proc.stderr


def test_server_exits_nonzero_on_missing_db_without_creating_it(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.db"
    env = os.environ.copy()
    env["DB_PATH"] = str(missing)
    env["STAFF_ID"] = "cb_worker"
    proc = subprocess.run(
        [sys.executable, "-m", "assistance.server"],
        env=env,
        input="",
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert not missing.exists()
    assert "reset" in proc.stderr.lower()
