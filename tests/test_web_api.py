"""Tests for the optional local HTTP-to-MCP bridge API (assistance/web_api.py)."""

from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from assistance.web_api import create_app


def test_web_api_end_to_end_role_flow(fresh_db: Path, monkeypatch) -> None:
    monkeypatch.setattr("assistance.web_api.UI_DB_PATH", fresh_db)
    client = TestClient(create_app())

    actors_res = client.get("/api/actors")
    assert actors_res.status_code == 200
    assert len(actors_res.json()["actors"]) == 6

    tools_res = client.get("/api/mcp/tools?staff_id=cb_worker")
    assert tools_res.status_code == 200
    assert len(tools_res.json()["tools"]) == 9

    # Worker creates Pending request.
    create_res = client.post(
        "/api/mcp/call",
        json={
            "staff_id": "cb_worker",
            "tool": "create_request",
            "arguments": {
                "participant_id": "cb_p1",
                "fund_id": "cb_rent",
                "purpose": "UI rent check",
                "amount_cents": 30_000,
                "client_key": "web-api-01",
            },
        },
    )
    assert create_res.status_code == 200
    body = create_res.json()
    assert body["isError"] is False
    assert body["response"]["ok"] is True
    req_id = body["response"]["data"]["id"]

    # Worker attempting approve returns FORBIDDEN through real stdio MCP.
    forbid_res = client.post(
        "/api/mcp/call",
        json={
            "staff_id": "cb_worker",
            "tool": "approve_request",
            "arguments": {"request_id": req_id},
        },
    )
    assert forbid_res.status_code == 200
    assert forbid_res.json()["isError"] is True
    assert forbid_res.json()["response"]["error"]["code"] == "FORBIDDEN"

    # Manager approves.
    approve_res = client.post(
        "/api/mcp/call",
        json={
            "staff_id": "cb_manager",
            "tool": "approve_request",
            "arguments": {"request_id": req_id},
        },
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["response"]["data"]["status"] == "Approved"

    # Finance pays.
    pay_res = client.post(
        "/api/mcp/call",
        json={
            "staff_id": "cb_finance",
            "tool": "record_payment",
            "arguments": {"request_id": req_id},
        },
    )
    assert pay_res.status_code == 200
    assert pay_res.json()["response"]["data"]["status"] == "Paid"

    # Verify summary balances.
    sum_res = client.post(
        "/api/mcp/call",
        json={
            "staff_id": "cb_finance",
            "tool": "get_fund_summary",
            "arguments": {"fund_id": "cb_rent"},
        },
    )
    assert sum_res.status_code == 200
    assert sum_res.json()["response"]["data"] == {
        "fund_id": "cb_rent",
        "currency": "USD",
        "allocation_cents": 1_000_000,
        "committed_cents": 0,
        "paid_cents": 30_000,
        "available_cents": 970_000,
    }


def test_reset_only_affects_demo_database(fresh_db: Path, monkeypatch, tmp_path: Path) -> None:
    demo = tmp_path / "ui-demo.db"
    monkeypatch.setenv("DB_PATH", str(fresh_db))
    monkeypatch.setattr("assistance.web_api.UI_DB_PATH", demo)
    before = fresh_db.read_bytes()
    with TestClient(create_app()) as client:
        assert client.post("/api/reset").status_code == 200
        assert client.get("/api/actors").json()["db_path"] == str(demo)
    assert demo.is_file()
    assert fresh_db.read_bytes() == before
