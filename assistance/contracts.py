"""Strict Pydantic v2 contracts and JSON Schema helpers for MCP tools."""

from __future__ import annotations

import json
import re
from typing import Annotated, Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from assistance.errors import ErrorCode

ID_REGEX = r"^[A-Za-z0-9_-]{1,64}$"
ID_COMPILED = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")
MAX_CENTS = 1_000_000_000_000

ID = Annotated[str, Field(strict=True, pattern=ID_REGEX, min_length=1, max_length=64)]
Cents = Annotated[int, Field(strict=True, ge=1, le=MAX_CENTS)]
Balance = Annotated[int, Field(strict=True, ge=0, le=MAX_CENTS)]
Status = Literal["Pending", "Approved", "Rejected", "Paid"]

ALL_ERROR_CODES: tuple[ErrorCode, ...] = (
    "INVALID_INPUT",
    "FORBIDDEN",
    "NOT_FOUND",
    "KEY_CONFLICT",
    "INVALID_STATE",
    "INSUFFICIENT_FUNDS",
    "BUSY",
    "INTERNAL",
)

T = TypeVar("T", bound=BaseModel)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _validate_exact_id(value: str) -> str:
    if not ID_COMPILED.fullmatch(value):
        raise ValueError("Identifier must match ^[A-Za-z0-9_-]{1,64}$.")
    return value


class EmptyInput(StrictModel):
    pass


class CreateRequestInput(StrictModel):
    participant_id: ID
    fund_id: ID
    purpose: str = Field(strict=True, min_length=1, max_length=500)
    amount_cents: Cents
    client_key: ID

    @field_validator("participant_id", "fund_id", "client_key", mode="after")
    @classmethod
    def check_id(cls, value: str) -> str:
        return _validate_exact_id(value)

    @field_validator("purpose", mode="before")
    @classmethod
    def trim_purpose(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value


class ByRequestInput(StrictModel):
    request_id: ID

    @field_validator("request_id", mode="after")
    @classmethod
    def check_id(cls, value: str) -> str:
        return _validate_exact_id(value)


class ListRequestsInput(StrictModel):
    status: Status | None = None


class GetFundSummaryInput(StrictModel):
    fund_id: ID

    @field_validator("fund_id", mode="after")
    @classmethod
    def check_id(cls, value: str) -> str:
        return _validate_exact_id(value)


class Participant(StrictModel):
    id: ID
    name: str = Field(strict=True, min_length=1)


class Fund(StrictModel):
    id: ID
    name: str = Field(strict=True, min_length=1)
    allocation_cents: Cents


class RequestRecord(StrictModel):
    id: ID
    participant_id: ID
    fund_id: ID
    purpose: str = Field(strict=True, min_length=1, max_length=500)
    amount_cents: Cents
    status: Status
    created_at: str = Field(strict=True, min_length=1)


class FundSummary(StrictModel):
    fund_id: ID
    currency: Literal["USD"] = "USD"
    allocation_cents: Cents
    committed_cents: Balance
    paid_cents: Balance
    available_cents: Balance


class ParticipantsData(StrictModel):
    participants: list[Participant]


class FundsData(StrictModel):
    funds: list[Fund]


class RequestsData(StrictModel):
    requests: list[RequestRecord]


class ErrorDetail(StrictModel):
    code: ErrorCode
    message: str = Field(strict=True, min_length=1)
    retryable: bool = Field(strict=True)


def build_input_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Generate a JSON Schema for tool input arguments."""
    return model.model_json_schema()


def build_output_schema(data_model: type[BaseModel]) -> dict[str, Any]:
    """Generate an object-rooted oneOf envelope JSON Schema for tool results."""
    raw_data = data_model.model_json_schema()
    defs = raw_data.pop("$defs", None)

    schema: dict[str, Any] = {
        "type": "object",
        "oneOf": [
            {
                "type": "object",
                "properties": {
                    "ok": {"type": "boolean", "const": True},
                    "data": raw_data,
                },
                "required": ["ok", "data"],
                "additionalProperties": False,
            },
            {
                "type": "object",
                "properties": {
                    "ok": {"type": "boolean", "const": False},
                    "error": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string", "enum": list(ALL_ERROR_CODES)},
                            "message": {"type": "string", "minLength": 1},
                            "retryable": {"type": "boolean"},
                        },
                        "required": ["code", "message", "retryable"],
                        "additionalProperties": False,
                    },
                },
                "required": ["ok", "error"],
                "additionalProperties": False,
            },
        ],
    }
    if defs:
        schema["$defs"] = defs
    return schema


def success_envelope(model: BaseModel) -> dict[str, Any]:
    return {"ok": True, "data": model.model_dump(mode="json")}


def serialize_envelope(envelope: dict[str, Any]) -> str:
    return json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)
