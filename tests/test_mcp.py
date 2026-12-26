"""R1-R7 real MCP stdio end-to-end tests covering Appendix A1 and A6."""

from __future__ import annotations

import asyncio
from pathlib import Path

import jsonschema
from mcp import ClientSession
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError

from assistance.demo import EXPECTED_TOOLS, build_server_params, parse_tool_result, run_demo


def test_demo_end_to_end_over_stdio(fresh_db: Path) -> None:
    outcome = asyncio.run(run_demo(fresh_db))
    assert outcome["pending_summary"]["available_cents"] == 1_000_000
    assert outcome["approved_summary"]["committed_cents"] == 30_000
    assert outcome["paid_summary"]["paid_cents"] == 30_000
    assert outcome["paid_summary"]["available_cents"] == 970_000

    # Restart a fresh server process without reset and confirm Paid persists.
    async def reread() -> None:
        async with stdio_client(build_server_params("cb_worker", fresh_db)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                res = parse_tool_result(
                    await session.call_tool("get_request", {"request_id": outcome["request_id"]})
                )
                assert res["ok"] is True
                assert res["data"]["status"] == "Paid"
                assert res["data"]["amount_cents"] == 30_000

    asyncio.run(reread())


def test_appendix_a1_story_reject_errors_and_schemas(fresh_db: Path) -> None:
    async def scenario() -> None:
        # 1. cb_worker: discovery, schema checks, create John's request, error checks.
        async with stdio_client(build_server_params("cb_worker", fresh_db)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                discovered = await session.list_tools()
                tools_by_name = {t.name: t for t in discovered.tools}
                assert set(tools_by_name) == EXPECTED_TOOLS
                for tool in discovered.tools:
                    assert tool.inputSchema["type"] == "object"
                    assert tool.outputSchema is not None
                    assert tool.outputSchema["type"] == "object"
                    assert "oneOf" in tool.outputSchema

                ps = parse_tool_result(await session.call_tool("list_participants", {}))
                jsonschema.validate(ps, tools_by_name["list_participants"].outputSchema)
                assert [p["id"] for p in ps["data"]["participants"]] == ["cb_p1", "cb_p2", "cb_p3"]

                fs = parse_tool_result(await session.call_tool("list_funds", {}))
                jsonschema.validate(fs, tools_by_name["list_funds"].outputSchema)
                assert fs["data"]["funds"][0]["id"] == "cb_rent"

                created = parse_tool_result(
                    await session.call_tool(
                        "create_request",
                        {
                            "participant_id": "cb_p1",
                            "fund_id": "cb_rent",
                            "purpose": "House rent",
                            "amount_cents": 30_000,
                            "client_key": "john-rent-01",
                        },
                    )
                )
                jsonschema.validate(created, tools_by_name["create_request"].outputSchema)
                john_id = created["data"]["id"]
                assert created["data"]["status"] == "Pending"
                assert created["data"]["created_at"].endswith("Z")

                s_pending = parse_tool_result(
                    await session.call_tool("get_fund_summary", {"fund_id": "cb_rent"})
                )
                assert s_pending["data"] == {
                    "fund_id": "cb_rent",
                    "currency": "USD",
                    "allocation_cents": 1_000_000,
                    "committed_cents": 0,
                    "paid_cents": 0,
                    "available_cents": 1_000_000,
                }

                # Invalid input through MCP returns INVALID_INPUT envelope (isError=True).
                bad_input = parse_tool_result(
                    await session.call_tool(
                        "create_request",
                        {
                            "participant_id": "cb_p1",
                            "fund_id": "cb_rent",
                            "purpose": "Bad amount",
                            "amount_cents": "300",
                            "client_key": "bad-01",
                        },
                    )
                )
                jsonschema.validate(bad_input, tools_by_name["create_request"].outputSchema)
                assert bad_input["ok"] is False
                assert bad_input["error"]["code"] == "INVALID_INPUT"
                assert bad_input["error"]["retryable"] is False

                # Wrong-role call through MCP returns FORBIDDEN envelope (isError=True).
                forbidden = parse_tool_result(
                    await session.call_tool("approve_request", {"request_id": john_id})
                )
                jsonschema.validate(forbidden, tools_by_name["approve_request"].outputSchema)
                assert forbidden["ok"] is False
                assert forbidden["error"]["code"] == "FORBIDDEN"
                assert forbidden["error"]["retryable"] is False

                # Unknown tool raises protocol-level McpError (JSON-RPC METHOD_NOT_FOUND).
                unknown_raised = False
                try:
                    await session.call_tool("delete_request", {"request_id": john_id})
                except McpError as exc:
                    unknown_raised = True
                    assert exc.error.code == -32601
                assert unknown_raised, "Expected McpError for unknown tool"

                # Fresh Pending request for reject_request scenario.
                fresh = parse_tool_result(
                    await session.call_tool(
                        "create_request",
                        {
                            "participant_id": "cb_p2",
                            "fund_id": "cb_rent",
                            "purpose": "Utilities",
                            "amount_cents": 15_000,
                            "client_key": "alice-util-01",
                        },
                    )
                )
                fresh_pending_id = fresh["data"]["id"]

        # 2. cb_manager: get_request, approve John, reject Alice, confirm INVALID_STATE.
        async with stdio_client(build_server_params("cb_manager", fresh_db)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                fetched = parse_tool_result(
                    await session.call_tool("get_request", {"request_id": john_id})
                )
                assert fetched["ok"] is True and fetched["data"]["id"] == john_id

                approved = parse_tool_result(
                    await session.call_tool("approve_request", {"request_id": john_id})
                )
                assert approved["ok"] is True and approved["data"]["status"] == "Approved"

                s_approved = parse_tool_result(
                    await session.call_tool("get_fund_summary", {"fund_id": "cb_rent"})
                )
                assert s_approved["data"] == {
                    "fund_id": "cb_rent",
                    "currency": "USD",
                    "allocation_cents": 1_000_000,
                    "committed_cents": 30_000,
                    "paid_cents": 0,
                    "available_cents": 970_000,
                }

                # Exercise reject_request on separate fresh Pending request.
                rejected = parse_tool_result(
                    await session.call_tool("reject_request", {"request_id": fresh_pending_id})
                )
                assert rejected["ok"] is True and rejected["data"]["status"] == "Rejected"

                s_after_reject = parse_tool_result(
                    await session.call_tool("get_fund_summary", {"fund_id": "cb_rent"})
                )
                assert s_after_reject["data"] == s_approved["data"]

                approve_after_reject = parse_tool_result(
                    await session.call_tool("approve_request", {"request_id": fresh_pending_id})
                )
                assert approve_after_reject["ok"] is False
                assert approve_after_reject["error"]["code"] == "INVALID_STATE"
                assert approve_after_reject["error"]["retryable"] is False

        # 3. cb_finance: pay John, list Paid, get summary, retry payment.
        async with stdio_client(build_server_params("cb_finance", fresh_db)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                paid = parse_tool_result(
                    await session.call_tool("record_payment", {"request_id": john_id})
                )
                assert paid["ok"] is True and paid["data"]["status"] == "Paid"

                listed = parse_tool_result(
                    await session.call_tool("list_requests", {"status": "Paid"})
                )
                assert listed["ok"] is True
                assert [r["id"] for r in listed["data"]["requests"]] == [john_id]

                summary = parse_tool_result(
                    await session.call_tool("get_fund_summary", {"fund_id": "cb_rent"})
                )
                assert summary == {
                    "ok": True,
                    "data": {
                        "fund_id": "cb_rent",
                        "currency": "USD",
                        "allocation_cents": 1_000_000,
                        "committed_cents": 0,
                        "paid_cents": 30_000,
                        "available_cents": 970_000,
                    },
                }

                retry_paid = parse_tool_result(
                    await session.call_tool("record_payment", {"request_id": john_id})
                )
                assert retry_paid == {
                    "ok": False,
                    "error": {
                        "code": "INVALID_STATE",
                        "message": "Payment requires an approved request.",
                        "retryable": False,
                    },
                }

    asyncio.run(scenario())


def test_cli_demo_twice_preserves_configured_database(fresh_db, actors, monkeypatch, capsys):
    from assistance.demo import main
    from tests.conftest import stage_request

    stage_request(fresh_db, actors, "cb", "Paid")
    before = fresh_db.read_bytes()
    monkeypatch.setenv("DB_PATH", str(fresh_db))
    for _ in range(2):
        assert main() == 0
        assert "Paid 0 30000 970000" in " ".join(capsys.readouterr().out.replace(",", "").split())
        assert fresh_db.read_bytes() == before


def test_same_session_reads_while_write_waits_for_lock(fresh_db: Path) -> None:
    import sqlite3

    async def scenario() -> None:
        params = build_server_params("cb_worker", fresh_db)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                lock = sqlite3.connect(fresh_db)
                try:
                    lock.execute("BEGIN IMMEDIATE")
                    # Both calls use one stdio session. The read can finish before
                    # the five-second busy timeout even though the write cannot.
                    pending = asyncio.create_task(session.call_tool("create_request", {
                        "participant_id": "cb_p1", "fund_id": "cb_rent",
                        "purpose": "Rent", "amount_cents": 100, "client_key": "parallel",
                    }))
                    await asyncio.sleep(0)  # Queue the write before the read.
                    result = await asyncio.wait_for(session.call_tool("list_requests", {}), 3)
                    assert parse_tool_result(result)["data"]["requests"] == []
                    assert not pending.done()
                finally:
                    lock.close()
                created = parse_tool_result(await asyncio.wait_for(pending, 5))
                assert created["data"]["status"] == "Pending"

    asyncio.run(scenario())
