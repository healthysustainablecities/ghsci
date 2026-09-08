from __future__ import annotations

import pytest
import shapely.wkb
from shapely.geometry import box

from ghsci.loaders.builtins import _grid_candidates
from ghsci.loaders.builtins._grid_registry import GridDefinition


@pytest.mark.unit
def test_vectorized_candidates_match_scalar_oracle_across_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    grid = GridDefinition(
        crs="EPSG:3857", cell_size_m=1.0, origin_x_m=0.0, origin_y_m=3.0
    )
    rows = range(0, 3)
    cols = range(0, 3)
    region = box(0.5, 0.5, 2.5, 2.5)
    monkeypatch.setattr(_grid_candidates, "_MAX_VECTOR_CANDIDATES", 4)

    actual_cells, actual_fractions = _grid_candidates.intersecting_grid_cells(
        grid, rows, cols, region
    )
    expected: list[tuple[int, int, bytes, float]] = []
    for row in rows:
        for col in cols:
            cell = box(*grid.cell_bounds(row, col))
            intersection_area = cell.intersection(region).area
            if intersection_area > 0.0:
                expected.append(
                    (
                        row,
                        col,
                        shapely.wkb.dumps(cell),
                        intersection_area / cell.area,
                    )
                )

    assert [
        (row, col, shapely.wkb.dumps(cell), fraction)
        for (row, col, cell), fraction in zip(
            actual_cells, actual_fractions, strict=True
        )
    ] == expected
