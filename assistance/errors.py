"""Domain error types and canonical MCP error codes."""

from __future__ import annotations

from typing import Literal

ErrorCode = Literal[
    "INVALID_INPUT",
    "FORBIDDEN",
    "NOT_FOUND",
    "KEY_CONFLICT",
    "INVALID_STATE",
    "INSUFFICIENT_FUNDS",
    "BUSY",
    "INTERNAL",
]


class AppError(Exception):
    """Structured application error mapped deterministically to MCP envelopes."""

    def __init__(self, code: ErrorCode, message: str, *, retryable: bool | None = None) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message: str = message
        self.retryable: bool = (code == "BUSY") if retryable is None else retryable

    def to_payload(self) -> dict[str, object]:
        return {
            "ok": False,
            "error": {
                "code": self.code,
                "message": self.message,
                "retryable": self.retryable,
            },
        }


class StartupError(Exception):
    """Fatal configuration or authentication error raised before serving MCP."""
