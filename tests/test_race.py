"""R3 and R6 concurrency tests using independent SQLite connections."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from assistance.auth import Actor
from assistance.contracts import ByRequestInput
from assistance.errors import AppError
from assistance.reset import reset_database
from assistance.service import approve_request, record_payment, reject_request
from tests.conftest import load_actor, raw_request_row, raw_summary, stage_request


def _outcome(fn) -> str:
    try:
        fn()
        return "OK"
    except AppError as exc:
        if exc.code in ("INSUFFICIENT_FUNDS", "INVALID_STATE"):
            return exc.code
        raise


@pytest.mark.parametrize("iteration", range(5))
def test_equal_amount_approval_race(tmp_path: Path, iteration: int) -> None:
    db_path = tmp_path / f"eq_race_{iteration}.db"
    reset_database(db_path)
    actors = {sid: load_actor(db_path, sid) for sid in ("ra_worker", "ra_manager", "ra_finance")}

    first_id = stage_request(
        db_path, actors, "ra", "Pending", amount_cents=30_000, client_key="eq-1"
    )
    second_id = stage_request(
        db_path, actors, "ra", "Pending", amount_cents=30_000, client_key="eq-2"
    )

    gate = Barrier(2, timeout=10)

    def attempt(request_id: str) -> str:
        gate.wait()
        return _outcome(
            lambda: approve_request(
                db_path, actors["ra_manager"], ByRequestInput(request_id=request_id)
            )
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt, rid) for rid in (first_id, second_id)]
        results = [future.result(timeout=20) for future in futures]

    assert sorted(results) == ["INSUFFICIENT_FUNDS", "OK"]
    statuses = [
        raw_request_row(db_path, "ra", first_id)["status"],
        raw_request_row(db_path, "ra", second_id)["status"],
    ]
    assert sorted(statuses) == ["Approved", "Pending"]
    assert raw_summary(db_path, "ra", "ra_rent") == (30_000, 0, 20_000)


@pytest.mark.parametrize("iteration", range(5))
def test_unequal_amount_approval_race(tmp_path: Path, iteration: int) -> None:
    db_path = tmp_path / f"uneq_race_{iteration}.db"
    reset_database(db_path)
    actors = {sid: load_actor(db_path, sid) for sid in ("ra_worker", "ra_manager", "ra_finance")}

    req_400 = stage_request(
        db_path, actors, "ra", "Pending", amount_cents=40_000, client_key="un-400"
    )
    req_300 = stage_request(
        db_path, actors, "ra", "Pending", amount_cents=30_000, client_key="un-300"
    )

    gate = Barrier(2, timeout=10)

    def attempt(request_id: str) -> str:
        gate.wait()
        return _outcome(
            lambda: approve_request(
                db_path, actors["ra_manager"], ByRequestInput(request_id=request_id)
            )
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt, rid) for rid in (req_400, req_300)]
        results = [future.result(timeout=20) for future in futures]

    assert sorted(results) == ["INSUFFICIENT_FUNDS", "OK"]
    r400 = raw_request_row(db_path, "ra", req_400)
    r300 = raw_request_row(db_path, "ra", req_300)
    assert r400 is not None and r300 is not None
    if r400["status"] == "Approved":
        assert r300["status"] == "Pending"
        assert raw_summary(db_path, "ra", "ra_rent") == (40_000, 0, 10_000)
    else:
        assert r300["status"] == "Approved"
        assert r400["status"] == "Pending"
        assert raw_summary(db_path, "ra", "ra_rent") == (30_000, 0, 20_000)


@pytest.mark.parametrize("iteration", range(5))
def test_approve_vs_reject_race_on_same_request(tmp_path: Path, iteration: int) -> None:
    db_path = tmp_path / f"ar_race_{iteration}.db"
    reset_database(db_path)
    actors = {sid: load_actor(db_path, sid) for sid in ("ra_worker", "ra_manager", "ra_finance")}
    req_id = stage_request(
        db_path, actors, "ra", "Pending", amount_cents=15_000, client_key="ar-1"
    )

    gate = Barrier(2, timeout=10)

    def run_approve() -> str:
        gate.wait()
        return _outcome(
            lambda: approve_request(db_path, actors["ra_manager"], ByRequestInput(request_id=req_id))
        )

    def run_reject() -> str:
        gate.wait()
        return _outcome(
            lambda: reject_request(db_path, actors["ra_manager"], ByRequestInput(request_id=req_id))
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_approve)
        f2 = pool.submit(run_reject)
        results = [f1.result(timeout=20), f2.result(timeout=20)]

    assert sorted(results) == ["INVALID_STATE", "OK"]
    row = raw_request_row(db_path, "ra", req_id)
    assert row is not None
    if row["status"] == "Approved":
        assert raw_summary(db_path, "ra", "ra_rent") == (15_000, 0, 35_000)
    else:
        assert row["status"] == "Rejected"
        assert raw_summary(db_path, "ra", "ra_rent") == (0, 0, 50_000)


@pytest.mark.parametrize("iteration", range(5))
def test_concurrent_payment_race_on_same_request(tmp_path: Path, iteration: int) -> None:
    db_path = tmp_path / f"pay_race_{iteration}.db"
    reset_database(db_path)
    actors = {sid: load_actor(db_path, sid) for sid in ("ra_worker", "ra_manager", "ra_finance")}
    req_id = stage_request(
        db_path, actors, "ra", "Approved", amount_cents=20_000, client_key="pay-1"
    )
    before = raw_request_row(db_path, "ra", req_id)
    assert before is not None

    gate = Barrier(2, timeout=10)

    def run_pay() -> str:
        gate.wait()
        return _outcome(
            lambda: record_payment(db_path, actors["ra_finance"], ByRequestInput(request_id=req_id))
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run_pay), pool.submit(run_pay)]
        results = [f.result(timeout=20) for f in futures]

    assert sorted(results) == ["INVALID_STATE", "OK"]
    after = raw_request_row(db_path, "ra", req_id)
    assert after is not None
    assert after["status"] == "Paid"
    assert after["decided_by"] == before["decided_by"]
    assert after["decided_at"] == before["decided_at"]
    assert after["paid_by"] == "ra_finance"
    assert after["paid_at"].endswith("Z")
    assert raw_summary(db_path, "ra", "ra_rent") == (0, 20_000, 30_000)


def test_lock_contention_returns_retryable_busy(fresh_db: Path, actors: dict[str, Actor]) -> None:
    req_id = stage_request(
        fresh_db, actors, "cb", "Pending", amount_cents=10_000, client_key="busy-1"
    )
    blocker = sqlite3.connect(str(fresh_db), isolation_level=None)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(AppError) as exc_info:
            approve_request(
                fresh_db,
                actors["cb_manager"],
                ByRequestInput(request_id=req_id),
                busy_timeout_ms=250,
            )
        assert exc_info.value.code == "BUSY"
        assert exc_info.value.retryable is True
        assert raw_request_row(fresh_db, "cb", req_id)["status"] == "Pending"
        assert raw_summary(fresh_db, "cb", "cb_rent") == (0, 0, 1_000_000)
    finally:
        if blocker.in_transaction:
            blocker.execute("ROLLBACK")
        blocker.close()

    # Once released, retrying the same call succeeds.
    approved = approve_request(
        fresh_db,
        actors["cb_manager"],
        ByRequestInput(request_id=req_id),
        busy_timeout_ms=250,
    )
    assert approved.status == "Approved"
    assert raw_summary(fresh_db, "cb", "cb_rent") == (10_000, 0, 990_000)


def test_concurrent_creation_reuses_request(fresh_db: Path, actors: dict[str, Actor]) -> None:
    gate = Barrier(2, timeout=10)

    def submit() -> str:
        gate.wait()
        return stage_request(fresh_db, actors, "cb", "Pending", client_key="same-intent")

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        first, second = [future.result(timeout=15) for future in futures]

    assert first == second
    conn = sqlite3.connect(fresh_db)
    try:
        assert conn.execute("SELECT id, status FROM requests").fetchall() == [(first, "Pending")]
    finally:
        conn.close()


def test_concurrent_approval_of_one_request(fresh_db: Path, actors: dict[str, Actor]) -> None:
    request_id = stage_request(fresh_db, actors, "ra", "Pending", amount_cents=20_000)
    gate = Barrier(2, timeout=10)

    def approve() -> str:
        gate.wait()
        return _outcome(lambda: approve_request(
            fresh_db, actors["ra_manager"], ByRequestInput(request_id=request_id)
        ))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(approve) for _ in range(2)]
        assert sorted(f.result(timeout=15) for f in futures) == ["INVALID_STATE", "OK"]
    assert raw_summary(fresh_db, "ra", "ra_rent") == (20_000, 0, 30_000)
