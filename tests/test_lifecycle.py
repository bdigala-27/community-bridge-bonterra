"""R3, R4, R5, and R6 lifecycle, balance arithmetic, and rollback tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from assistance.auth import Actor
from assistance.contracts import ByRequestInput, CreateRequestInput, GetFundSummaryInput
from assistance.errors import AppError
from assistance.service import (
    approve_request,
    create_request,
    get_fund_summary,
    record_payment,
    reject_request,
)
from tests.conftest import raw_request_row, raw_summary, snapshot_db, stage_request

TRANSITIONS = {
    "Pending":  ("Approved", "Rejected", "INVALID_STATE"),
    "Approved": ("INVALID_STATE", "INVALID_STATE", "Paid"),
    "Rejected": ("INVALID_STATE", "INVALID_STATE", "INVALID_STATE"),
    "Paid":     ("INVALID_STATE", "INVALID_STATE", "INVALID_STATE"),
}
ACTIONS = (
    ("approve_request", 0, "cb_manager", approve_request),
    ("reject_request", 1, "cb_manager", reject_request),
    ("record_payment", 2, "cb_finance", record_payment),
)


def test_appendix_a2_three_participant_story(fresh_db: Path, actors: dict[str, Actor]) -> None:
    story = [
        ("create",  "cb_p1",  30_000, "Pending",       0,      0, 1_000_000),
        ("approve", "cb_p1",  30_000, "Approved", 30_000,      0,   970_000),
        ("create",  "cb_p2",  50_000, "Pending",  30_000,      0,   970_000),
        ("approve", "cb_p2",  50_000, "Approved", 80_000,      0,   920_000),
        ("pay",     "cb_p1",  30_000, "Paid",     50_000, 30_000,   920_000),
        ("create",  "cb_p3", 100_000, "Pending",  50_000, 30_000,   920_000),
        ("reject",  "cb_p3", 100_000, "Rejected", 50_000, 30_000,   920_000),
        ("pay",     "cb_p2",  50_000, "Paid",          0, 80_000,   920_000),
    ]
    ids: dict[str, str] = {}
    for idx, (action, participant, amount, exp_status, exp_c, exp_p, exp_a) in enumerate(story):
        if action == "create":
            res = create_request(
                fresh_db,
                actors["cb_worker"],
                CreateRequestInput(
                    participant_id=participant,
                    fund_id="cb_rent",
                    purpose=f"Assistance for {participant}",
                    amount_cents=amount,
                    client_key=f"a2-{idx}",
                ),
            )
            ids[participant] = res.id
        elif action == "approve":
            res = approve_request(
                fresh_db, actors["cb_manager"], ByRequestInput(request_id=ids[participant])
            )
        elif action == "reject":
            res = reject_request(
                fresh_db, actors["cb_manager"], ByRequestInput(request_id=ids[participant])
            )
        elif action == "pay":
            res = record_payment(
                fresh_db, actors["cb_finance"], ByRequestInput(request_id=ids[participant])
            )
        else:
            raise AssertionError(action)

        assert res.status == exp_status
        summary = get_fund_summary(
            fresh_db, actors["cb_finance"], GetFundSummaryInput(fund_id="cb_rent")
        )
        assert (summary.committed_cents, summary.paid_cents, summary.available_cents) == (
            exp_c,
            exp_p,
            exp_a,
        )
        assert raw_summary(fresh_db, "cb", "cb_rent") == (exp_c, exp_p, exp_a)

    conn = sqlite3.connect(str(fresh_db))
    try:
        counts = dict(
            conn.execute(
                "SELECT status, COUNT(*) FROM requests WHERE org_id = 'cb' GROUP BY status"
            ).fetchall()
        )
    finally:
        conn.close()
    assert counts == {"Paid": 2, "Rejected": 1}
    assert raw_summary(fresh_db, "ra", "ra_rent") == (0, 0, 50_000)


def test_second_fund_in_same_org_is_isolated(fresh_db: Path, actors: dict[str, Actor]) -> None:
    conn = sqlite3.connect(str(fresh_db))
    try:
        conn.execute(
            "INSERT INTO funds (org_id, id, name, allocation_cents) "
            "VALUES ('cb', 'cb_util', 'Utility Fund', 200000)"
        )
        conn.commit()
    finally:
        conn.close()

    r_rent = stage_request(
        fresh_db, actors, "cb", "Approved", amount_cents=30_000, fund_id="cb_rent", client_key="sf-r"
    )
    r_util = stage_request(
        fresh_db, actors, "cb", "Paid", amount_cents=12_000, fund_id="cb_util", client_key="sf-u"
    )
    assert r_rent != r_util
    assert raw_summary(fresh_db, "cb", "cb_rent") == (30_000, 0, 970_000)
    assert raw_summary(fresh_db, "cb", "cb_util") == (0, 12_000, 188_000)


@pytest.mark.parametrize("initial_status", ["Pending", "Approved", "Rejected", "Paid"])
@pytest.mark.parametrize("action_name,col_idx,actor_key,fn", ACTIONS)
def test_state_transition_matrix(
    fresh_db: Path,
    actors: dict[str, Actor],
    initial_status: str,
    action_name: str,
    col_idx: int,
    actor_key: str,
    fn,
) -> None:
    req_id = stage_request(
        fresh_db, actors, "cb", initial_status, amount_cents=10_000, client_key="mtx-1"
    )
    before_row = raw_request_row(fresh_db, "cb", req_id)
    assert before_row is not None
    before_snap = snapshot_db(fresh_db)
    expected = TRANSITIONS[initial_status][col_idx]

    if expected == "INVALID_STATE":
        with pytest.raises(AppError) as exc_info:
            fn(fresh_db, actors[actor_key], ByRequestInput(request_id=req_id))
        assert exc_info.value.code == "INVALID_STATE"
        assert exc_info.value.retryable is False
        assert snapshot_db(fresh_db) == before_snap
    else:
        res = fn(fresh_db, actors[actor_key], ByRequestInput(request_id=req_id))
        assert res.status == expected
        after_row = raw_request_row(fresh_db, "cb", req_id)
        assert after_row is not None

        # Immutable fields never change.
        for field in ("participant_id", "fund_id", "purpose", "amount_cents", "created_by", "created_at"):
            assert after_row[field] == before_row[field]

        if expected in ("Approved", "Rejected"):
            assert after_row["decided_by"] == "cb_manager"
            assert after_row["decided_at"].endswith("Z")
            assert after_row["paid_by"] is None
            assert after_row["paid_at"] is None
        elif expected == "Paid":
            assert after_row["decided_by"] == before_row["decided_by"]
            assert after_row["decided_at"] == before_row["decided_at"]
            assert after_row["paid_by"] == "cb_finance"
            assert after_row["paid_at"].endswith("Z")


def test_exact_balance_succeeds_and_one_cent_over_fails(
    fresh_db: Path, actors: dict[str, Actor]
) -> None:
    exact = stage_request(fresh_db, actors, "ra", "Pending", amount_cents=50_000, client_key="ex-1")
    approved = approve_request(fresh_db, actors["ra_manager"], ByRequestInput(request_id=exact))
    assert approved.status == "Approved"
    assert raw_summary(fresh_db, "ra", "ra_rent") == (50_000, 0, 0)


def test_one_cent_over_balance_fails_and_remains_pending(
    fresh_db: Path, actors: dict[str, Actor]
) -> None:
    over = stage_request(fresh_db, actors, "ra", "Pending", amount_cents=50_001, client_key="ov-1")
    before = snapshot_db(fresh_db)
    with pytest.raises(AppError) as exc_info:
        approve_request(fresh_db, actors["ra_manager"], ByRequestInput(request_id=over))
    assert exc_info.value.code == "INSUFFICIENT_FUNDS"
    assert exc_info.value.retryable is False
    assert snapshot_db(fresh_db) == before
    assert raw_summary(fresh_db, "ra", "ra_rent") == (0, 0, 50_000)


def test_metadata_pairs_for_pending_and_rejected(fresh_db: Path, actors: dict[str, Actor]) -> None:
    p_id = stage_request(fresh_db, actors, "cb", "Pending", client_key="meta-p")
    p_row = raw_request_row(fresh_db, "cb", p_id)
    assert p_row is not None
    assert p_row["created_by"] == "cb_worker"
    assert p_row["created_at"].endswith("Z")
    assert p_row["decided_by"] is None
    assert p_row["decided_at"] is None
    assert p_row["paid_by"] is None
    assert p_row["paid_at"] is None

    r_id = stage_request(fresh_db, actors, "cb", "Rejected", client_key="meta-r")
    r_row = raw_request_row(fresh_db, "cb", r_id)
    assert r_row is not None
    assert r_row["decided_by"] == "cb_manager"
    assert r_row["decided_at"].endswith("Z")
    assert r_row["paid_by"] is None
    assert r_row["paid_at"] is None


def test_lost_payment_response_retry_leaves_metadata_unchanged(
    fresh_db: Path, actors: dict[str, Actor]
) -> None:
    req_id = stage_request(fresh_db, actors, "cb", "Paid", amount_cents=30_000, client_key="lp-1")
    before = snapshot_db(fresh_db)
    with pytest.raises(AppError) as exc_info:
        record_payment(fresh_db, actors["cb_finance"], ByRequestInput(request_id=req_id))
    assert exc_info.value.code == "INVALID_STATE"
    assert exc_info.value.message == "Payment requires an approved request."
    assert snapshot_db(fresh_db) == before


def test_interrupted_transaction_rolls_back_cleanly(fresh_db: Path, actors: dict[str, Actor]) -> None:
    req_id = stage_request(fresh_db, actors, "cb", "Pending", amount_cents=25_000, client_key="rb-1")
    before = snapshot_db(fresh_db)

    def boom() -> None:
        raise RuntimeError("Injected fault before commit")

    with pytest.raises(RuntimeError, match="Injected fault"):
        approve_request(
            fresh_db,
            actors["cb_manager"],
            ByRequestInput(request_id=req_id),
            _after_write_hook=boom,
        )
    assert snapshot_db(fresh_db) == before

    # New connection can retry and succeed cleanly.
    res = approve_request(fresh_db, actors["cb_manager"], ByRequestInput(request_id=req_id))
    assert res.status == "Approved"
    assert raw_summary(fresh_db, "cb", "cb_rent") == (25_000, 0, 975_000)


def test_db_check_constraints_reject_inconsistent_status_pairs(fresh_db: Path) -> None:
    conn = sqlite3.connect(str(fresh_db))
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        # Pending with decided_by set.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO requests (
                    org_id, id, participant_id, fund_id, purpose, amount_cents, status,
                    client_key, created_by, created_at, decided_by, decided_at
                ) VALUES (
                    'cb', 'chk-1', 'cb_p1', 'cb_rent', 'Bad', 100, 'Pending',
                    'ck1', 'cb_worker', '2026-12-26T00:00:00Z', 'cb_manager', '2026-12-26T00:01:00Z'
                )
                """
            )
        # Paid missing paid_at.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO requests (
                    org_id, id, participant_id, fund_id, purpose, amount_cents, status,
                    client_key, created_by, created_at, decided_by, decided_at, paid_by, paid_at
                ) VALUES (
                    'cb', 'chk-2', 'cb_p1', 'cb_rent', 'Bad', 100, 'Paid',
                    'ck2', 'cb_worker', '2026-12-26T00:00:00Z', 'cb_manager', '2026-12-26T00:01:00Z',
                    'cb_finance', NULL
                )
                """
            )
    finally:
        conn.close()
