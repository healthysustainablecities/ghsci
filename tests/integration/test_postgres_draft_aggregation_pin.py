"""Postgres migration ``0017``: drafts that never chose a grid keep the fishnet.

The Postgres expression of ``global/0002``, pinned on the same cases as
``tests/contract/duckdb/test_draft_aggregation_pin.py``. The upgrade path: a
deployment that has not applied ``0017`` holds the drafts, and booting the
adapter applies it to them.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.settings.draft import normalize_draft  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402
from tests._support.draft_pins import postgres_pinned  # noqa: E402
from tests.contract.duckdb.test_draft_aggregation_pin import CASES  # noqa: E402

_PIN = "0017_pin_implicit_draft_aggregation.sql"
_FISHNET = {"method": "metric_regular"}


def test_booting_applies_0017_to_drafts_that_never_chose_a_grid(tmp_path: Path) -> None:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    stored = postgres_pinned(dsn, tmp_path, _PIN, [draft for _, draft, _, _ in CASES])
    for (label, draft, pinned, grid), after in zip(CASES, stored, strict=True):
        expected = {**draft, "aggregation": _FISHNET} if pinned else draft  # type: ignore[dict-item]
        assert after == expected, label
        if grid is not None:
            assert normalize_draft(after)["aggregation"]["method"] == grid, label
