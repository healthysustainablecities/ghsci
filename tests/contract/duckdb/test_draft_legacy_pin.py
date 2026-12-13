"""Migration ``global/0004``: drafts keep legacy GHSCI 4.16 and its grid.

ProjectConfig's defaults moved back to the GHSCI method on the canonical grid
(ADR 0021): ``methodology`` from legacy_v4_16 to legacy_v0, and ``aggregation``
from legacy GHSCI's 100 m grid (``legacy_grid``) to the canonical lattice. A
stored draft without one of those keys would follow the new default on its next
run, so the migration writes the old default into exactly those drafts, key by
key, and into nothing else. The Postgres expression (``0025``) is pinned on the
same cases by ``tests/integration/test_postgres_draft_legacy_pin.py``.
"""

from __future__ import annotations

_LEGACY = {"methodology": "legacy_v4_16"}
_LEGACY_GRID = {"aggregation": {"method": "legacy_grid"}}
_CANONICAL_200 = {"method": "canonical", "active_grid_name": "g1_mollweide_200m"}

# (label, stored draft, draft after the migration (None = unchanged), grid it
# must resolve to)
CASES: list[tuple[str, object, object, str | None]] = [
    (
        "never chose anything",
        {"name": "a"},
        {"name": "a", **_LEGACY, **_LEGACY_GRID},
        "legacy_grid",
    ),
    (
        "web draft: grid chosen, method not",
        {"aggregation": _CANONICAL_200, "population": {"round_value": False}},
        {
            **_LEGACY,
            "aggregation": _CANONICAL_200,
            "population": {"round_value": False},
        },
        "canonical",
    ),
    (
        "method chosen, grid not",
        {"methodology": "legacy_v0"},
        {"methodology": "legacy_v0", **_LEGACY_GRID},
        "legacy_grid",
    ),
    (
        "population null",
        {"population": None},
        {"population": None, **_LEGACY, **_LEGACY_GRID},
        "legacy_grid",
    ),
    (
        "chose both",
        {
            "methodology": "v1",
            "aggregation": {"method": "metric_regular", "grid_size_m": 30},
        },
        None,
        "metric_regular",
    ),
    (
        "legacy parity project",
        {
            "methodology": "legacy_v4_16",
            "aggregation": {"method": "legacy_grid"},
            "population": {"round_value": True},
        },
        None,
        "legacy_grid",
    ),
    # Pre-`aggregation` drafts: draft.py moves the grid keys at read, so no
    # `aggregation` is written; the method is pinned as usual.
    (
        "legacy grid keys under population",
        {"population": {"grid_method": "metric_regular", "grid_size_m": 250}},
        {
            **_LEGACY,
            "population": {"grid_method": "metric_regular", "grid_size_m": 250},
        },
        "metric_regular",
    ),
    ("explicit nulls", {"methodology": None, "aggregation": None}, None, None),
    ("no draft", None, None, None),
]
