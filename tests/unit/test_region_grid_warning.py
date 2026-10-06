"""The grid-size warning the Aggregation and Region settings pages show verbatim.

It is read by people who have never heard of a "ceiling" or of "retained" cells, so it
says what would happen in their terms: how many cells, what the limit is, what to do.
"""

from __future__ import annotations

import pytest
from shapely.geometry import box

from ghsci.api.region_service import _grid_estimate
from ghsci.loaders.builtins._grid_allocation import MAX_MATERIALIZED_GRID_CELLS

pytestmark = pytest.mark.unit


def test_a_grid_too_fine_for_the_region_is_explained_plainly() -> None:
    # ~5 degrees square at 100 m is far past the limit.
    estimated, warning = _grid_estimate(box(0.0, 0.0, 5.0, 5.0), 100.0)

    assert estimated > MAX_MATERIALIZED_GRID_CELLS
    assert warning == (
        f"At 100 m, this region would have about {estimated:,} cells. "
        f"The limit is {MAX_MATERIALIZED_GRID_CELLS:,}, so the run would be refused. "
        "Choose larger cells or a smaller region."
    )
    for jargon in ("ceiling", "retain", "aggregation grid", "data preparation"):
        assert jargon not in warning


def test_a_grid_the_region_can_take_has_no_warning() -> None:
    estimated, warning = _grid_estimate(box(-15.5, 28.0, -15.3, 28.2), 100.0)

    assert 0 < estimated <= MAX_MATERIALIZED_GRID_CELLS
    assert warning is None
