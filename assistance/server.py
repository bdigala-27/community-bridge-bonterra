"""Low-level stdio MCP server with single typed tool registry."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonschema
import mcp.types as types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import McpError
from pydantic import BaseModel, ValidationError

from assistance import __version__, service
from assistance.auth import Actor, Role, load_actor_from_env
from assistance.contracts import (
    ByRequestInput,
    CreateRequestInput,
    EmptyInput,
    FundsData,
    FundSummary,
    GetFundSummaryInput,
    ListRequestsInput,
    ParticipantsData,
    RequestRecord,
    RequestsData,
    build_input_schema,
    build_output_schema,
    serialize_envelope,
    success_envelope,
)
from assistance.db import resolve_db_path
from assistance.errors import AppError, StartupError

logger = logging.getLogger("assistance.server")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    allowed_roles: frozenset[Role]
    handler: Callable[[Path, Actor, Any], BaseModel]


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="list_participants",
        description="Find all local participants",
        input_model=EmptyInput,
        output_model=ParticipantsData,
        allowed_roles=service.READ_ROLES,
        handler=service.list_participants,
    ),
    ToolSpec(
        name="list_funds",
        description="Find all local funds",
        input_model=EmptyInput,
        output_model=FundsData,
        allowed_roles=service.READ_ROLES,
        handler=service.list_funds,
    ),
    ToolSpec(
        name="create_request",
        description="Submit a Pending request without reserving money",
        input_model=CreateRequestInput,
        output_model=RequestRecord,
        allowed_roles=service.WORKER_ONLY,
        handler=service.create_request,
    ),
    ToolSpec(
        name="approve_request",
        description="Reserve the full request if affordable",
        input_model=ByRequestInput,
        output_model=RequestRecord,
        allowed_roles=service.MANAGER_ONLY,
        handler=service.approve_request,
    ),
    ToolSpec(
        name="reject_request",
        description="Decline a Pending request without spending",
        input_model=ByRequestInput,
        output_model=RequestRecord,
        allowed_roles=service.MANAGER_ONLY,
        handler=service.reject_request,
    ),
    ToolSpec(
        name="record_payment",
        description="Mark the full approved amount paid",
        input_model=ByRequestInput,
        output_model=RequestRecord,
        allowed_roles=service.FINANCE_ONLY,
        handler=service.record_payment,
    ),
    ToolSpec(
        name="get_request",
        description="Read one local request and status",
        input_model=ByRequestInput,
        output_model=RequestRecord,
        allowed_roles=service.READ_ROLES,
        handler=service.get_request,
    ),
    ToolSpec(
        name="list_requests",
        description="Read local requests, optionally by status",
        input_model=ListRequestsInput,
        output_model=RequestsData,
        allowed_roles=service.READ_ROLES,
        handler=service.list_requests,
    ),
    ToolSpec(
        name="get_fund_summary",
        description="Read one fund's current USD balances",
        input_model=GetFundSummaryInput,
        output_model=FundSummary,
        allowed_roles=service.READ_ROLES,
        handler=service.get_fund_summary,
    ),
)

TOOL_REGISTRY: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}
OUTPUT_SCHEMAS: dict[str, dict[str, Any]] = {
    spec.name: build_output_schema(spec.output_model) for spec in TOOL_SPECS
}
INPUT_SCHEMAS: dict[str, dict[str, Any]] = {
    spec.name: build_input_schema(spec.input_model) for spec in TOOL_SPECS
}


def _to_tool_result(envelope: dict[str, Any], *, is_error: bool) -> types.CallToolResult:
    text = serialize_envelope(envelope)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structuredContent=envelope,
        isError=is_error,
    )


def _format_validation_error(exc: ValidationError) -> str:
    first = exc.errors(include_url=False)[0] if exc.errors() else None
    if first is None:
        return "Invalid tool arguments."
    loc = ".".join(str(part) for part in first.get("loc", ()))
    msg = str(first.get("msg", "Invalid value."))
    return f"Invalid input for '{loc}': {msg}" if loc else f"Invalid input: {msg}"


def _execute_tool(spec: ToolSpec, db_path: Path, actor: Actor, arguments: Any) -> types.CallToolResult:
    if not isinstance(arguments, dict):
        err = AppError("INVALID_INPUT", "Tool arguments must be a JSON object.")
        return _to_tool_result(err.to_payload(), is_error=True)

    try:
        validated_input = spec.input_model.model_validate(arguments)
    except ValidationError as exc:
        err = AppError("INVALID_INPUT", _format_validation_error(exc))
        return _to_tool_result(err.to_payload(), is_error=True)

    try:
        service.require_role(actor, spec.allowed_roles)
        raw_output = spec.handler(db_path, actor, validated_input)
        validated_output = spec.output_model.model_validate(raw_output.model_dump(mode="python"))
        envelope = success_envelope(validated_output)
        jsonschema.validate(instance=envelope, schema=OUTPUT_SCHEMAS[spec.name])
        return _to_tool_result(envelope, is_error=False)
    except AppError as exc:
        envelope = exc.to_payload()
        jsonschema.validate(instance=envelope, schema=OUTPUT_SCHEMAS[spec.name])
        return _to_tool_result(envelope, is_error=True)
    except Exception:
        logger.exception("Unhandled error while executing tool '%s'", spec.name)
        err = AppError("INTERNAL", "An internal error occurred.")
        envelope = err.to_payload()
        jsonschema.validate(instance=envelope, schema=OUTPUT_SCHEMAS[spec.name])
        return _to_tool_result(envelope, is_error=True)


def create_server(db_path: Path, actor: Actor) -> Server:
    server = Server("community-bridge-assistance")

    @server.list_tools()
    async def handle_list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name=spec.name,
                description=spec.description,
                inputSchema=INPUT_SCHEMAS[spec.name],
                outputSchema=OUTPUT_SCHEMAS[spec.name],
            )
            for spec in TOOL_SPECS
        ]

    async def handle_call_tool(req: types.CallToolRequest) -> types.ServerResult:
        tool_name = req.params.name
        spec = TOOL_REGISTRY.get(tool_name)
        if spec is None:
            raise McpError(
                types.ErrorData(
                    code=types.METHOD_NOT_FOUND,
                    message=f"Unknown tool: {tool_name}",
                )
            )
        arguments = {} if req.params.arguments is None else req.params.arguments
        # A SQLite lock wait must not stall unrelated calls on this session.
        result = await asyncio.to_thread(_execute_tool, spec, db_path, actor, arguments)
        return types.ServerResult(result)

    # Register directly so unknown tools propagate McpError as a JSON-RPC protocol error
    # and invalid inputs return the canonical structured error envelope.
    server.request_handlers[types.CallToolRequest] = handle_call_tool
    return server


async def run_stdio(db_path: Path, actor: Actor) -> None:
    server = create_server(db_path, actor)
    init_options = InitializationOptions(
        server_name="community-bridge-assistance",
        server_version=__version__,
        capabilities=server.get_capabilities(
            notification_options=NotificationOptions(),
            experimental_capabilities={},
        ),
    )
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, init_options)


def main() -> int:
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        db_path = resolve_db_path()
        actor = load_actor_from_env(db_path)
    except StartupError as exc:
        print(f"Startup failed: {exc}", file=sys.stderr)
        return 1
    except Exception:
        logger.exception("Unexpected startup failure")
        print("Startup failed due to an internal error.", file=sys.stderr)
        return 1

    try:
        asyncio.run(run_stdio(db_path, actor))
    except KeyboardInterrupt:
        return 0
    except Exception:
        logger.exception("Fatal server error")
        print("Server terminated due to an internal error.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
