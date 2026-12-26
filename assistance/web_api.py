"""Local HTTP-to-MCP bridge server for the interactive review UI.

Every API call spawns the real stdio MCP server (`python -m assistance.server`)
with the selected STAFF_ID and shared DB_PATH so RBAC, nonprofit isolation,
validation, and transactions are executed identically to any MCP client.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import uvicorn
from mcp import ClientSession
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from assistance.db import REPO_ROOT, resolve_db_path
from assistance.demo import build_server_params, parse_tool_result
from assistance.errors import StartupError
from assistance.reset import reset_database

UI_DIST_DIR = REPO_ROOT / "ui" / "dist"

ACTORS: list[dict[str, Any]] = [
    {
        "staff_id": "cb_worker",
        "org_id": "cb",
        "org_name": "Community Bridge",
        "role": "worker",
        "label": "Case Worker",
        "write_tools": ["create_request"],
    },
    {
        "staff_id": "cb_manager",
        "org_id": "cb",
        "org_name": "Community Bridge",
        "role": "manager",
        "label": "Program Manager",
        "write_tools": ["approve_request", "reject_request"],
    },
    {
        "staff_id": "cb_finance",
        "org_id": "cb",
        "org_name": "Community Bridge",
        "role": "finance",
        "label": "Finance Officer",
        "write_tools": ["record_payment"],
    },
    {
        "staff_id": "ra_worker",
        "org_id": "ra",
        "org_name": "River Aid",
        "role": "worker",
        "label": "Case Worker",
        "write_tools": ["create_request"],
    },
    {
        "staff_id": "ra_manager",
        "org_id": "ra",
        "org_name": "River Aid",
        "role": "manager",
        "label": "Program Manager",
        "write_tools": ["approve_request", "reject_request"],
    },
    {
        "staff_id": "ra_finance",
        "org_id": "ra",
        "org_name": "River Aid",
        "role": "finance",
        "label": "Finance Officer",
        "write_tools": ["record_payment"],
    },
]


def _ensure_db_exists() -> Path:
    db_path = resolve_db_path()
    if not db_path.is_file():
        raise StartupError(
            f"Database file not found at '{db_path}'. Click 'Reset Fixtures' or run "
            "'python -m assistance.reset' first."
        )
    return db_path


async def get_actors(_request: Request) -> JSONResponse:
    db_path = resolve_db_path()
    return JSONResponse(
        {
            "actors": ACTORS,
            "db_path": str(db_path),
            "db_exists": db_path.is_file(),
        }
    )


async def list_mcp_tools(request: Request) -> JSONResponse:
    staff_id = request.query_params.get("staff_id", "cb_worker").strip()
    try:
        db_path = _ensure_db_exists()
    except StartupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)

    t0 = time.perf_counter()
    try:
        async with stdio_client(build_server_params(staff_id, db_path)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                discovered = await session.list_tools()
                tools = [
                    {
                        "name": t.name,
                        "description": t.description,
                        "inputSchema": t.inputSchema,
                        "outputSchema": t.outputSchema,
                    }
                    for t in discovered.tools
                ]
    except Exception as exc:
        return JSONResponse(
            {"error": f"Failed to discover MCP tools as '{staff_id}': {exc}"},
            status_code=500,
        )

    duration_ms = round((time.perf_counter() - t0) * 1000)
    return JSONResponse({"staff_id": staff_id, "duration_ms": duration_ms, "tools": tools})


async def call_mcp_tool(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return JSONResponse({"error": "Invalid JSON body."}, status_code=400)

    if not isinstance(body, dict):
        return JSONResponse({"error": "Request body must be a JSON object."}, status_code=400)

    staff_id = body.get("staff_id")
    tool = body.get("tool")
    arguments = body.get("arguments", {})

    if not isinstance(staff_id, str) or not staff_id.strip():
        return JSONResponse({"error": "'staff_id' is required."}, status_code=400)
    if not isinstance(tool, str) or not tool.strip():
        return JSONResponse({"error": "'tool' is required."}, status_code=400)
    if not isinstance(arguments, dict):
        return JSONResponse({"error": "'arguments' must be a JSON object."}, status_code=400)

    try:
        db_path = _ensure_db_exists()
    except StartupError as exc:
        return JSONResponse(
            {
                "staff_id": staff_id,
                "tool": tool,
                "arguments": arguments,
                "isError": True,
                "duration_ms": 0,
                "response": {
                    "ok": False,
                    "error": {"code": "INTERNAL", "message": str(exc), "retryable": False},
                },
            },
            status_code=503,
        )

    t0 = time.perf_counter()
    try:
        async with stdio_client(build_server_params(staff_id.strip(), db_path)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                raw_result = await session.call_tool(tool.strip(), arguments)
                envelope = parse_tool_result(raw_result)
                duration_ms = round((time.perf_counter() - t0) * 1000)
                return JSONResponse(
                    {
                        "staff_id": staff_id.strip(),
                        "tool": tool.strip(),
                        "arguments": arguments,
                        "isError": bool(raw_result.isError),
                        "duration_ms": duration_ms,
                        "response": envelope,
                    }
                )
    except McpError as exc:
        duration_ms = round((time.perf_counter() - t0) * 1000)
        return JSONResponse(
            {
                "staff_id": staff_id.strip(),
                "tool": tool.strip(),
                "arguments": arguments,
                "isError": True,
                "duration_ms": duration_ms,
                "protocolError": {"code": exc.error.code, "message": exc.error.message},
                "response": {
                    "ok": False,
                    "error": {
                        "code": "INVALID_INPUT",
                        "message": f"MCP protocol error ({exc.error.code}): {exc.error.message}",
                        "retryable": False,
                    },
                },
            },
            status_code=400,
        )
    except Exception as exc:
        duration_ms = round((time.perf_counter() - t0) * 1000)
        return JSONResponse(
            {
                "staff_id": staff_id.strip(),
                "tool": tool.strip(),
                "arguments": arguments,
                "isError": True,
                "duration_ms": duration_ms,
                "response": {
                    "ok": False,
                    "error": {
                        "code": "INTERNAL",
                        "message": f"Server subprocess error: {exc}",
                        "retryable": False,
                    },
                },
            },
            status_code=500,
        )


async def reset_fixtures(_request: Request) -> JSONResponse:
    try:
        path = reset_database(resolve_db_path())
    except Exception as exc:
        return JSONResponse({"error": f"Reset failed: {exc}"}, status_code=500)
    return JSONResponse({"ok": True, "db_path": str(path)})


async def spa_fallback(request: Request) -> Response:
    index = UI_DIST_DIR / "index.html"
    if index.is_file():
        return FileResponse(index)
    return JSONResponse(
        {
            "message": "UI build not found. Run 'npm run build' in ui/ or start Vite dev server.",
            "api_endpoints": ["/api/actors", "/api/mcp/tools", "/api/mcp/call", "/api/reset"],
        }
    )


def create_app() -> Starlette:
    routes: list[Any] = [
        Route("/api/actors", get_actors, methods=["GET"]),
        Route("/api/mcp/tools", list_mcp_tools, methods=["GET"]),
        Route("/api/mcp/call", call_mcp_tool, methods=["POST"]),
        Route("/api/reset", reset_fixtures, methods=["POST"]),
    ]
    if (UI_DIST_DIR / "assets").is_dir():
        routes.append(Mount("/assets", app=StaticFiles(directory=str(UI_DIST_DIR / "assets"))))
    routes.append(Route("/{path:path}", spa_fallback, methods=["GET"]))

    middleware = [
        Middleware(
            CORSMiddleware,
            allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Content-Type"],
        )
    ]
    return Starlette(routes=routes, middleware=middleware)


app = create_app()


def main() -> int:
    try:
        db_path = resolve_db_path()
        if not db_path.is_file():
            print(
                f"Note: DB not found at '{db_path}'. Click 'Reset Fixtures' in the UI "
                "or run 'python -m assistance.reset'.",
                file=sys.stderr,
            )
    except StartupError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    print("Starting Community Bridge Web UI + MCP Bridge on http://127.0.0.1:8000")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
