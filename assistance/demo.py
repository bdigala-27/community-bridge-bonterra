"""End-to-end stdio MCP demo launching separate worker, manager, and finance processes."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from assistance.db import REPO_ROOT, resolve_db_path
from assistance.reset import reset_database

EXPECTED_TOOLS = {
    "list_participants",
    "list_funds",
    "create_request",
    "approve_request",
    "reject_request",
    "record_payment",
    "get_request",
    "list_requests",
    "get_fund_summary",
}


def build_server_params(staff_id: str, db_path: Path) -> StdioServerParameters:
    env = os.environ.copy()
    env["STAFF_ID"] = staff_id
    env["DB_PATH"] = str(db_path.resolve())
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "assistance.server"],
        env=env,
        cwd=str(REPO_ROOT),
    )


def parse_tool_result(result: Any) -> dict[str, Any]:
    assert len(result.content) == 1, f"Expected 1 content block, got {len(result.content)}"
    text = result.content[0].text
    parsed_text = json.loads(text)
    assert result.structuredContent is not None, "Missing structuredContent"
    assert parsed_text == result.structuredContent, (
        f"Text content does not match structuredContent: {parsed_text} != {result.structuredContent}"
    )
    assert bool(result.isError) == (not parsed_text["ok"]), "isError flag mismatch"
    return parsed_text


async def run_demo(db_path: Path | None = None, *, client_key: str | None = None) -> dict[str, Any]:
    resolved_db = resolve_db_path(db_path)
    key = client_key or f"demo-john-{uuid.uuid4().hex[:10]}"

    # 1. Worker subprocess: discover tools, resolve John + fund, create Pending request.
    async with stdio_client(build_server_params("cb_worker", resolved_db)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            discovered = await session.list_tools()
            names = {t.name for t in discovered.tools}
            assert names == EXPECTED_TOOLS, f"Unexpected tool set: {names}"
            for tool in discovered.tools:
                assert tool.inputSchema.get("type") == "object"
                assert tool.outputSchema is not None and tool.outputSchema.get("type") == "object"

            participants = parse_tool_result(await session.call_tool("list_participants", {}))
            assert participants["ok"] is True
            john = next(p for p in participants["data"]["participants"] if p["id"] == "cb_p1")

            funds = parse_tool_result(await session.call_tool("list_funds", {}))
            assert funds["ok"] is True
            rent = next(f for f in funds["data"]["funds"] if f["id"] == "cb_rent")

            created = parse_tool_result(
                await session.call_tool(
                    "create_request",
                    {
                        "participant_id": john["id"],
                        "fund_id": rent["id"],
                        "purpose": "Rent",
                        "amount_cents": 30_000,
                        "client_key": key,
                    },
                )
            )
            assert created["ok"] is True
            request_id = created["data"]["id"]
            assert created["data"]["status"] == "Pending"

            pending_summary = parse_tool_result(
                await session.call_tool("get_fund_summary", {"fund_id": rent["id"]})
            )
            assert pending_summary == {
                "ok": True,
                "data": {
                    "fund_id": "cb_rent",
                    "currency": "USD",
                    "allocation_cents": 1_000_000,
                    "committed_cents": 0,
                    "paid_cents": 0,
                    "available_cents": 1_000_000,
                },
            }

    # 2. Manager subprocess: inspect request, approve full amount, verify committed.
    async with stdio_client(build_server_params("cb_manager", resolved_db)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            seen = parse_tool_result(
                await session.call_tool("get_request", {"request_id": request_id})
            )
            assert seen["ok"] is True and seen["data"]["status"] == "Pending"

            approved = parse_tool_result(
                await session.call_tool("approve_request", {"request_id": request_id})
            )
            assert approved["ok"] is True and approved["data"]["status"] == "Approved"

            approved_summary = parse_tool_result(
                await session.call_tool("get_fund_summary", {"fund_id": "cb_rent"})
            )
            assert approved_summary == {
                "ok": True,
                "data": {
                    "fund_id": "cb_rent",
                    "currency": "USD",
                    "allocation_cents": 1_000_000,
                    "committed_cents": 30_000,
                    "paid_cents": 0,
                    "available_cents": 970_000,
                },
            }

    # 3. Finance subprocess: record payment, read Paid, verify final summary.
    async with stdio_client(build_server_params("cb_finance", resolved_db)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            paid = parse_tool_result(
                await session.call_tool("record_payment", {"request_id": request_id})
            )
            assert paid["ok"] is True and paid["data"]["status"] == "Paid"

            reread = parse_tool_result(
                await session.call_tool("get_request", {"request_id": request_id})
            )
            assert reread["ok"] is True and reread["data"]["status"] == "Paid"

            paid_summary = parse_tool_result(
                await session.call_tool("get_fund_summary", {"fund_id": "cb_rent"})
            )
            assert paid_summary == {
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

    return {
        "request_id": request_id,
        "client_key": key,
        "pending_summary": pending_summary["data"],
        "approved_summary": approved_summary["data"],
        "paid_summary": paid_summary["data"],
    }


def main() -> int:
    try:
        # Each run owns its fixtures, even when DB_PATH points to a populated DB.
        with TemporaryDirectory(prefix="community-bridge-") as directory:
            path = reset_database(Path(directory) / "demo.db")
            result = asyncio.run(run_demo(path))
    except Exception as exc:
        print(f"Demo failed: {exc}", file=sys.stderr)
        return 1

    print(f"Request ID: {result['request_id']} (key: {result['client_key']})")
    print("State          Committed      Paid     Available (USD cents)")
    for label, key in (
        ("Pending", "pending_summary"),
        ("Approved", "approved_summary"),
        ("Paid", "paid_summary"),
    ):
        s = result[key]
        print(
            f"{label:<10} {s['committed_cents']:>13,} {s['paid_cents']:>9,} {s['available_cents']:>13,}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
