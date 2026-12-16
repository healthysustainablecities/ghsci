"""Tier 2 — the static problem table emits byte-identical bodies to the eight
hand-written handlers it replaced.

Each expected body below is the OLD handler's literal output (status, code,
title, detail-mode, context shape), so a table edit that would change any
wire byte fails here by name.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from starlette.requests import Request

from ghsci.api.body import JsonParseError
from ghsci.api.errors import (
    _STATIC_PROBLEMS,
    _static_problem_handler,
    project_in_use_handler,
)
from ghsci.api.pagination import InvalidCursorError, UnsupportedCursorVersionError
from ghsci.settings.serialization import YamlParseError
from ghsci.storage.errors import NotFoundError, UnresolvableConfigError
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    UnknownProjectError,
    UnknownSnapshotError,
)

pytestmark = pytest.mark.unit


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/x",
            "headers": [],
            "query_string": b"",
        }
    )


def _body(exc: Exception) -> tuple[int, dict[str, Any]]:
    spec = next(s for t, s in _STATIC_PROBLEMS.items() if type(exc) is t)
    # A loop of its own: once any earlier test on this worker has used
    # ``asyncio.run``, ``get_event_loop`` raises instead of making one.
    response = asyncio.run(_static_problem_handler(spec)(_request(), exc))
    return response.status_code, json.loads(bytes(response.body))


BASE = "https://docs.ghsci.org/errors/"

CASES: list[tuple[Exception, int, dict[str, Any]]] = [
    (
        UnknownProjectError("p-1"),
        404,
        {
            "type": f"{BASE}not_found",
            "title": "Project not found",
            "status": 404,
            "detail": "p-1",
            "code": "not_found",
            "context": {"project_id": "p-1"},
        },
    ),
    (
        UnknownSnapshotError("s-1"),
        404,
        {
            "type": f"{BASE}not_found",
            "title": "Snapshot not found",
            "status": 404,
            "detail": "s-1",
            "code": "not_found",
            "context": {"snapshot_id": "s-1"},
        },
    ),
    (
        NotFoundError("no run r-1", context={"run_id": "r-1"}),
        404,
        {
            "type": f"{BASE}not_found",
            "title": "Resource not found",
            "status": 404,
            "detail": "no run r-1",
            "code": "not_found",
            "context": {"run_id": "r-1"},
        },
    ),
    (
        UnresolvableConfigError("bespoke region"),
        400,
        {
            "type": f"{BASE}unresolvable_config",
            "title": "Project config cannot be applied in v1",
            "status": 400,
            "detail": "bespoke region",
            "code": "unresolvable_config",
        },
    ),
    (
        InvalidCursorError("bad"),
        400,
        {
            "type": f"{BASE}invalid_cursor",
            "title": "Invalid cursor",
            "status": 400,
            "detail": "The page_token could not be decoded; re-issue without it.",
            "code": "invalid_cursor",
        },
    ),
    (
        UnsupportedCursorVersionError("9"),
        400,
        {
            "type": f"{BASE}cursor_version_unsupported",
            "title": "Cursor version unsupported",
            "status": 400,
            "detail": (
                "Cursor was issued by an older API release; "
                "re-issue without page_token."
            ),
            "code": "cursor_version_unsupported",
            "context": {"version": "9"},
        },
    ),
    (
        YamlParseError("line 3"),
        400,
        {
            "type": f"{BASE}yaml_parse_error",
            "title": "Could not parse YAML body",
            "status": 400,
            "detail": "line 3",
            "code": "yaml_parse_error",
        },
    ),
    (
        JsonParseError("EOF"),
        400,
        {
            "type": f"{BASE}request_validation_failed",
            "title": "Request body is not valid JSON",
            "status": 400,
            "detail": "EOF",
            "code": "request_validation_failed",
        },
    ),
]


def test_every_table_entry_has_a_pinned_case() -> None:
    assert {type(e) for e, _, _ in CASES} == set(_STATIC_PROBLEMS)


@pytest.mark.parametrize("exc,status,expected", CASES, ids=lambda c: type(c).__name__)
def test_static_problem_bodies_are_unchanged(
    exc: Exception, status: int, expected: dict[str, Any]
) -> None:
    got_status, got = _body(exc)
    assert got_status == status
    assert got == expected


def test_the_busy_detail_names_no_operation_the_caller_may_not_be_doing() -> None:
    """``ProjectInUseError`` is raised by delete, reset, cleanup, compaction and
    a template replay alike: the detail is the reason, not a guess at which."""

    exc = ProjectInUseError("p-1", reason="the project is being deleted")
    response = asyncio.run(project_in_use_handler(_request(), exc))
    detail = json.loads(bytes(response.body))["detail"]
    assert detail == (
        "The project is busy: the project is being deleted. "
        "Wait for it to finish, or cancel it first."
    )
