"""Migration ``global/0002``: drafts that never chose a grid keep the fishnet.

ProjectConfig's default analysis grid moved from the metric fishnet to the
canonical lattice. A stored draft without an ``aggregation`` section would follow
the new default on its next run, so the migration writes the fishnet into exactly
those drafts, and into nothing else. The Postgres expression (``0017``) is pinned
on the same cases by ``tests/integration/test_postgres_draft_aggregation_pin.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.settings.draft import normalize_draft
from tests.contract.duckdb._draft_pins import duckdb_pinned

_PIN = "0002_pin_implicit_draft_aggregation.sql"
_FISHNET = {"method": "metric_regular"}

# (label, stored draft, whether the migration pins it, grid it must resolve to)
CASES: list[tuple[str, object, bool, str | None]] = [
    (
        "never chose",
        {"name": "a", "population": {"round_value": False}},
        True,
        "metric_regular",
    ),
    ("population null", {"name": "b", "population": None}, True, "metric_regular"),
    (
        "chose the standard grid",
        {
            "aggregation": {
                "method": "canonical",
                "active_grid_name": "g1_mollweide_200m",
            }
        },
        False,
        "canonical",
    ),
    (
        "chose a 30 m fishnet",
        {"aggregation": {"method": "metric_regular", "grid_size_m": 30}},
        False,
        "metric_regular",
    ),
    # Pre-`aggregation` drafts: draft.py moves these keys at read, so the stored
    # bytes stay as they are and the grid comes from the legacy keys.
    (
        "legacy canonical keys",
        {"population": {"grid_method": "canonical"}},
        False,
        "canonical",
    ),
    (
        "legacy grain only",
        {"population": {"grid_size_m": 250}},
        False,
        "metric_regular",
    ),
    ("explicit null", {"aggregation": None}, False, None),
    ("no draft", None, False, None),
]


@pytest.mark.contract
def test_upgrade_pins_only_drafts_that_never_chose_a_grid(tmp_path: Path) -> None:
    stored = duckdb_pinned(tmp_path, _PIN, [draft for _, draft, _, _ in CASES])
    for (label, draft, pinned, grid), after in zip(CASES, stored, strict=True):
        expected = {**draft, "aggregation": _FISHNET} if pinned else draft  # type: ignore[dict-item]
        assert after == expected, label
        if grid is not None:
            assert normalize_draft(after)["aggregation"]["method"] == grid, label
