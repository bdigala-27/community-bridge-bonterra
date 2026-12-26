"""Core domain service: authorization, scoping, state machine, and transactions."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable
from pathlib import Path

from assistance.auth import Actor, Role
from assistance.contracts import (
    ByRequestInput,
    CreateRequestInput,
    EmptyInput,
    Fund,
    FundsData,
    FundSummary,
    GetFundSummaryInput,
    ListRequestsInput,
    Participant,
    ParticipantsData,
    RequestRecord,
    RequestsData,
)
from assistance.db import (
    DEFAULT_BUSY_TIMEOUT_MS,
    begin_immediate,
    db_connection,
    is_busy_error,
    rollback_quietly,
    utc_now_iso,
)
from assistance.errors import AppError

FaultHook = Callable[[], None]

READ_ROLES: frozenset[Role] = frozenset({"worker", "manager", "finance"})
WORKER_ONLY: frozenset[Role] = frozenset({"worker"})
MANAGER_ONLY: frozenset[Role] = frozenset({"manager"})
FINANCE_ONLY: frozenset[Role] = frozenset({"finance"})

NOT_FOUND_PARTICIPANT = "Participant not found."
NOT_FOUND_FUND = "Fund not found."
NOT_FOUND_REQUEST = "Request not found."


def require_role(actor: Actor, allowed_roles: frozenset[Role]) -> None:
    if actor.role not in allowed_roles:
        raise AppError("FORBIDDEN", "You do not have permission to perform this action.")


def _row_to_request(row: sqlite3.Row) -> RequestRecord:
    return RequestRecord(
        id=str(row["id"]),
        participant_id=str(row["participant_id"]),
        fund_id=str(row["fund_id"]),
        purpose=str(row["purpose"]),
        amount_cents=int(row["amount_cents"]),
        status=row["status"],
        created_at=str(row["created_at"]),
    )


def _fetch_fund_summary(conn: sqlite3.Connection, org_id: str, fund_id: str) -> FundSummary:
    row = conn.execute(
        """
        SELECT
            f.id AS fund_id,
            f.allocation_cents AS allocation_cents,
            COALESCE(
                SUM(CASE WHEN r.status = 'Approved' THEN r.amount_cents ELSE 0 END),
                0
            ) AS committed_cents,
            COALESCE(
                SUM(CASE WHEN r.status = 'Paid' THEN r.amount_cents ELSE 0 END),
                0
            ) AS paid_cents
        FROM funds f
        LEFT JOIN requests r
            ON r.org_id = f.org_id AND r.fund_id = f.id
        WHERE f.org_id = ? AND f.id = ?
        GROUP BY f.org_id, f.id, f.allocation_cents
        """,
        (org_id, fund_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", NOT_FOUND_FUND)

    allocation = int(row["allocation_cents"])
    committed = int(row["committed_cents"])
    paid = int(row["paid_cents"])
    available = allocation - committed - paid
    if available < 0 or (committed + paid + available) != allocation:
        raise AppError("INTERNAL", "Fund balance invariant check failed.")

    return FundSummary(
        fund_id=str(row["fund_id"]),
        currency="USD",
        allocation_cents=allocation,
        committed_cents=committed,
        paid_cents=paid,
        available_cents=available,
    )


def _fetch_scoped_request_row(
    conn: sqlite3.Connection, org_id: str, request_id: str
) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT id, participant_id, fund_id, purpose, amount_cents, status, created_at
        FROM requests
        WHERE org_id = ? AND id = ?
        """,
        (org_id, request_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", NOT_FOUND_REQUEST)
    return row


def list_participants(
    db_path: Path,
    actor: Actor,
    params: EmptyInput | None = None,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> ParticipantsData:
    del params
    require_role(actor, READ_ROLES)
    with db_connection(db_path, busy_timeout_ms=busy_timeout_ms) as conn:
        rows = conn.execute(
            "SELECT id, name FROM participants WHERE org_id = ? ORDER BY id ASC",
            (actor.org_id,),
        ).fetchall()
    return ParticipantsData(
        participants=[Participant(id=str(r["id"]), name=str(r["name"])) for r in rows]
    )


def list_funds(
    db_path: Path,
    actor: Actor,
    params: EmptyInput | None = None,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> FundsData:
    del params
    require_role(actor, READ_ROLES)
    with db_connection(db_path, busy_timeout_ms=busy_timeout_ms) as conn:
        rows = conn.execute(
            "SELECT id, name, allocation_cents FROM funds WHERE org_id = ? ORDER BY id ASC",
            (actor.org_id,),
        ).fetchall()
    return FundsData(
        funds=[
            Fund(
                id=str(r["id"]),
                name=str(r["name"]),
                allocation_cents=int(r["allocation_cents"]),
            )
            for r in rows
        ]
    )


def get_request(
    db_path: Path,
    actor: Actor,
    params: ByRequestInput,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> RequestRecord:
    require_role(actor, READ_ROLES)
    with db_connection(db_path, busy_timeout_ms=busy_timeout_ms) as conn:
        row = _fetch_scoped_request_row(conn, actor.org_id, params.request_id)
    return _row_to_request(row)


def list_requests(
    db_path: Path,
    actor: Actor,
    params: ListRequestsInput,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> RequestsData:
    require_role(actor, READ_ROLES)
    with db_connection(db_path, busy_timeout_ms=busy_timeout_ms) as conn:
        if params.status is None:
            rows = conn.execute(
                """
                SELECT id, participant_id, fund_id, purpose, amount_cents, status, created_at
                FROM requests
                WHERE org_id = ?
                ORDER BY id ASC
                """,
                (actor.org_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, participant_id, fund_id, purpose, amount_cents, status, created_at
                FROM requests
                WHERE org_id = ? AND status = ?
                ORDER BY id ASC
                """,
                (actor.org_id, params.status),
            ).fetchall()
    return RequestsData(requests=[_row_to_request(r) for r in rows])


def get_fund_summary(
    db_path: Path,
    actor: Actor,
    params: GetFundSummaryInput,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> FundSummary:
    require_role(actor, READ_ROLES)
    with db_connection(db_path, busy_timeout_ms=busy_timeout_ms) as conn:
        return _fetch_fund_summary(conn, actor.org_id, params.fund_id)


def create_request(
    db_path: Path,
    actor: Actor,
    params: CreateRequestInput,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    _after_write_hook: FaultHook | None = None,
) -> RequestRecord:
    require_role(actor, WORKER_ONLY)
    canonical_purpose = params.purpose.strip()
    if not canonical_purpose or len(canonical_purpose) > 500:
        raise AppError("INVALID_INPUT", "Purpose must be 1 to 500 trimmed characters.")

    with db_connection(db_path, busy_timeout_ms=busy_timeout_ms) as conn:
        try:
            begin_immediate(conn)
            existing = conn.execute(
                """
                SELECT id, participant_id, fund_id, purpose, amount_cents, status, created_at
                FROM requests
                WHERE org_id = ? AND created_by = ? AND client_key = ?
                """,
                (actor.org_id, actor.id, params.client_key),
            ).fetchone()
            if existing is not None:
                same_payload = (
                    str(existing["participant_id"]) == params.participant_id
                    and str(existing["fund_id"]) == params.fund_id
                    and str(existing["purpose"]) == canonical_purpose
                    and int(existing["amount_cents"]) == params.amount_cents
                )
                if not same_payload:
                    raise AppError(
                        "KEY_CONFLICT",
                        "Client key was already used with different request details.",
                    )
                result = _row_to_request(existing)
                conn.execute("COMMIT")
                return result

            participant = conn.execute(
                "SELECT id FROM participants WHERE org_id = ? AND id = ?",
                (actor.org_id, params.participant_id),
            ).fetchone()
            if participant is None:
                raise AppError("NOT_FOUND", NOT_FOUND_PARTICIPANT)

            fund = conn.execute(
                "SELECT id FROM funds WHERE org_id = ? AND id = ?",
                (actor.org_id, params.fund_id),
            ).fetchone()
            if fund is None:
                raise AppError("NOT_FOUND", NOT_FOUND_FUND)

            request_id = str(uuid.uuid4())
            created_at = utc_now_iso()
            conn.execute(
                """
                INSERT INTO requests (
                    org_id, id, participant_id, fund_id, purpose,
                    amount_cents, status, client_key, created_by, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?, ?, ?)
                """,
                (
                    actor.org_id,
                    request_id,
                    params.participant_id,
                    params.fund_id,
                    canonical_purpose,
                    params.amount_cents,
                    params.client_key,
                    actor.id,
                    created_at,
                ),
            )
            if _after_write_hook is not None:
                _after_write_hook()

            created_row = _fetch_scoped_request_row(conn, actor.org_id, request_id)
            result = _row_to_request(created_row)
            conn.execute("COMMIT")
            return result
        except AppError:
            rollback_quietly(conn)
            raise
        except sqlite3.OperationalError as exc:
            rollback_quietly(conn)
            if is_busy_error(exc):
                raise AppError("BUSY", "Database is busy; please retry.", retryable=True) from exc
            raise
        except Exception:
            rollback_quietly(conn)
            raise


def approve_request(
    db_path: Path,
    actor: Actor,
    params: ByRequestInput,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    _after_write_hook: FaultHook | None = None,
) -> RequestRecord:
    require_role(actor, MANAGER_ONLY)
    with db_connection(db_path, busy_timeout_ms=busy_timeout_ms) as conn:
        try:
            begin_immediate(conn)
            current = _fetch_scoped_request_row(conn, actor.org_id, params.request_id)
            if str(current["status"]) != "Pending":
                raise AppError("INVALID_STATE", "Approval requires a pending request.")

            summary = _fetch_fund_summary(conn, actor.org_id, str(current["fund_id"]))
            amount = int(current["amount_cents"])
            if summary.available_cents < amount:
                raise AppError(
                    "INSUFFICIENT_FUNDS",
                    "Insufficient available funds to approve this request.",
                )

            decided_at = utc_now_iso()
            cursor = conn.execute(
                """
                UPDATE requests
                SET status = 'Approved', decided_by = ?, decided_at = ?
                WHERE org_id = ? AND id = ? AND status = 'Pending'
                """,
                (actor.id, decided_at, actor.org_id, params.request_id),
            )
            if cursor.rowcount != 1:
                raise AppError("INVALID_STATE", "Approval requires a pending request.")

            if _after_write_hook is not None:
                _after_write_hook()

            updated = _fetch_scoped_request_row(conn, actor.org_id, params.request_id)
            result = _row_to_request(updated)
            conn.execute("COMMIT")
            return result
        except AppError:
            rollback_quietly(conn)
            raise
        except sqlite3.OperationalError as exc:
            rollback_quietly(conn)
            if is_busy_error(exc):
                raise AppError("BUSY", "Database is busy; please retry.", retryable=True) from exc
            raise
        except Exception:
            rollback_quietly(conn)
            raise


def reject_request(
    db_path: Path,
    actor: Actor,
    params: ByRequestInput,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    _after_write_hook: FaultHook | None = None,
) -> RequestRecord:
    require_role(actor, MANAGER_ONLY)
    with db_connection(db_path, busy_timeout_ms=busy_timeout_ms) as conn:
        try:
            begin_immediate(conn)
            current = _fetch_scoped_request_row(conn, actor.org_id, params.request_id)
            if str(current["status"]) != "Pending":
                raise AppError("INVALID_STATE", "Rejection requires a pending request.")

            decided_at = utc_now_iso()
            cursor = conn.execute(
                """
                UPDATE requests
                SET status = 'Rejected', decided_by = ?, decided_at = ?
                WHERE org_id = ? AND id = ? AND status = 'Pending'
                """,
                (actor.id, decided_at, actor.org_id, params.request_id),
            )
            if cursor.rowcount != 1:
                raise AppError("INVALID_STATE", "Rejection requires a pending request.")

            if _after_write_hook is not None:
                _after_write_hook()

            updated = _fetch_scoped_request_row(conn, actor.org_id, params.request_id)
            result = _row_to_request(updated)
            conn.execute("COMMIT")
            return result
        except AppError:
            rollback_quietly(conn)
            raise
        except sqlite3.OperationalError as exc:
            rollback_quietly(conn)
            if is_busy_error(exc):
                raise AppError("BUSY", "Database is busy; please retry.", retryable=True) from exc
            raise
        except Exception:
            rollback_quietly(conn)
            raise


def record_payment(
    db_path: Path,
    actor: Actor,
    params: ByRequestInput,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    _after_write_hook: FaultHook | None = None,
) -> RequestRecord:
    require_role(actor, FINANCE_ONLY)
    with db_connection(db_path, busy_timeout_ms=busy_timeout_ms) as conn:
        try:
            begin_immediate(conn)
            current = _fetch_scoped_request_row(conn, actor.org_id, params.request_id)
            if str(current["status"]) != "Approved":
                raise AppError("INVALID_STATE", "Payment requires an approved request.")

            paid_at = utc_now_iso()
            cursor = conn.execute(
                """
                UPDATE requests
                SET status = 'Paid', paid_by = ?, paid_at = ?
                WHERE org_id = ? AND id = ? AND status = 'Approved'
                """,
                (actor.id, paid_at, actor.org_id, params.request_id),
            )
            if cursor.rowcount != 1:
                raise AppError("INVALID_STATE", "Payment requires an approved request.")

            if _after_write_hook is not None:
                _after_write_hook()

            updated = _fetch_scoped_request_row(conn, actor.org_id, params.request_id)
            result = _row_to_request(updated)
            conn.execute("COMMIT")
            return result
        except AppError:
            rollback_quietly(conn)
            raise
        except sqlite3.OperationalError as exc:
            rollback_quietly(conn)
            if is_busy_error(exc):
                raise AppError("BUSY", "Database is busy; please retry.", retryable=True) from exc
            raise
        except Exception:
            rollback_quietly(conn)
            raise
