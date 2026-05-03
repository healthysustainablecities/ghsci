"""Cursor-based pagination per ``docs/architecture/17_API_DESIGN.md``.

Tokens are opaque to clients but are deterministic: a base64url-encoded
JSON dict prefixed with a version byte (``v1.``). The version byte
exists so we can rotate the encoding scheme later without silently
breaking active cursors — old-format tokens return ``400`` with
``code=cursor_version_unsupported`` so clients reset to the first page.
"""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

CURSOR_VERSION = "v1"


class InvalidCursorError(ValueError):
    code = "invalid_cursor"


class UnsupportedCursorVersionError(ValueError):
    code = "cursor_version_unsupported"


def encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    return f"{CURSOR_VERSION}.{body}"


def decode_cursor(token: str) -> dict[str, Any]:
    try:
        version, body = token.split(".", 1)
    except ValueError as exc:
        raise InvalidCursorError("malformed cursor token") from exc
    if version != CURSOR_VERSION:
        raise UnsupportedCursorVersionError(version)
    padding = "=" * (-len(body) % 4)
    try:
        raw = base64.urlsafe_b64decode(body + padding)
    except (binascii.Error, ValueError) as exc:
        raise InvalidCursorError("cursor payload not base64url") from exc
    try:
        decoded = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise InvalidCursorError("cursor payload not JSON") from exc
    if not isinstance(decoded, dict):
        raise InvalidCursorError("cursor payload must be a JSON object")
    return decoded


class PageEnvelope[T](BaseModel):
    """Standard list-endpoint response shape (PEP 695 generic)."""

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    next_page_token: str | None = None
    total_estimate: int | None = Field(
        default=None,
        description=(
            "Optional; backends that cannot compute cheaply omit. The "
            "frontend treats it as a hint, not a contract."
        ),
    )
