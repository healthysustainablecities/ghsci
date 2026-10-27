"""Tier 2 — the error catalogue lists every code the API can answer.

A problem's ``type`` is ``https://docs.ghsci.org/errors/<code>``: a promise that a
page documents that code. ``docs/errors.md`` is that page, one row per code. A
code the app can send with no row, a row with the wrong status, or a ``type``
that stops naming the catalogue fails here by name.

The codes come from where the handlers take them, not from a second list:

- every ``ProblemError`` subclass (each declares its own code and status);
- every ``StorageError`` subclass, through ``storage_error_handler``, except where
  the static table maps the type itself;
- the static table (``errors._STATIC_PROBLEMS``) and the codes a bare
  ``HTTPException`` takes (``errors.HTTP_EXCEPTION_PROBLEMS``);
- the few literals written inline by a handler or a middleware, below.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

import pytest

import ghsci.api.app  # noqa: F401 — imports every route module and its errors
import ghsci.api.auth_errors  # noqa: F401
from ghsci.api.errors import (
    _STATIC_PROBLEMS,
    HTTP_EXCEPTION_PROBLEMS,
    ProblemError,
)
from ghsci.api.problem_types import PROBLEM_TYPE_BASE
from ghsci.storage.errors import StorageError

pytestmark = pytest.mark.unit

_CATALOGUE = Path(__file__).resolve().parents[3] / "docs" / "errors.md"

#: Codes written inline where a problem is built by hand.
_INLINE: dict[str, int] = {
    # errors.project_in_use_handler
    "conflict": 409,
    # errors.request_validation_handler / validation_handler
    "request_validation_failed": 400,
    # errors.unhandled_exception_handler
    "internal_error": 500,
    # origin_guard._REJECTION_BODY
    "cross_origin_rejected": 403,
    # middleware.body_size.BodySizeLimitMiddleware._reject
    "payload_too_large": 413,
}

_ROW = re.compile(r'^\| <a id="([a-z0-9_]+)"></a>`([a-z0-9_]+)` \| ([0-9, ]+) \|')


def _subclasses(cls: type) -> Iterator[type]:
    for sub in cls.__subclasses__():
        yield sub
        yield from _subclasses(sub)


def _codes() -> dict[str, set[int]]:
    codes: dict[str, set[int]] = defaultdict(set)
    for problem in _subclasses(ProblemError):
        codes[problem.problem_code].add(problem.http_status)
    for error in _subclasses(StorageError):
        if error not in _STATIC_PROBLEMS:
            codes[error.code].add(error.status)
    for spec in _STATIC_PROBLEMS.values():
        codes[spec.code].add(spec.status)
    for status, (code, _title) in HTTP_EXCEPTION_PROBLEMS.items():
        codes[code].add(status)
    for code, status in _INLINE.items():
        codes[code].add(status)
    return codes


def _catalogue() -> dict[str, set[int]]:
    rows: dict[str, set[int]] = {}
    for line in _CATALOGUE.read_text(encoding="utf-8").splitlines():
        match = _ROW.match(line)
        if match is None:
            continue
        anchor, code, statuses = match.groups()
        assert anchor == code, f"row {code} has the anchor #{anchor}"
        assert code not in rows, f"{code} is listed twice"
        rows[code] = {int(s) for s in statuses.split(",")}
    return rows


def test_every_code_the_api_answers_has_a_row() -> None:
    listed = _catalogue()
    missing = sorted(set(_codes()) - set(listed))
    assert not missing, f"codes with no row in docs/errors.md: {missing}"


def test_every_row_gives_the_status_the_code_arrives_with() -> None:
    listed = _catalogue()
    wrong = {
        code: (sorted(statuses), sorted(listed[code]))
        for code, statuses in _codes().items()
        if code in listed and statuses != listed[code]
    }
    assert not wrong, f"code: (answered with, catalogue says): {wrong}"


def test_no_row_documents_a_code_nothing_answers() -> None:
    stale = sorted(set(_catalogue()) - set(_codes()))
    assert not stale, f"rows for codes the API no longer answers: {stale}"


def test_problem_types_name_the_catalogue() -> None:
    """Every ``type`` is the base followed by the code, the anchor of its row."""
    assert PROBLEM_TYPE_BASE == "https://docs.ghsci.org/errors/"
    text = _CATALOGUE.read_text(encoding="utf-8")
    assert f"`{PROBLEM_TYPE_BASE}<code>`" in text
