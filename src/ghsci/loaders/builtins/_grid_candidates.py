"""Chunked Shapely-2 candidate construction for regular metric lattices."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
import shapely

from ghsci.indicators._abort import raise_if_aborted

from ghsci.loaders.builtins._grid_registry import GridDefinition

_MAX_VECTOR_CANDIDATES = 1_000_000
"""Bound transient coordinate/geometry arrays while retaining vector throughput."""


def intersecting_grid_cells(
    grid: GridDefinition,
    rows: Sequence[int],
    cols: Sequence[int],
    region_in_grid_crs: Any,
) -> tuple[list[tuple[int, int, Any]], list[float]]:
    """Return intersecting ``(row, col, cell)`` values and overlap fractions.

    The result is globally row-major and byte-equivalent to constructing each
    box and intersecting it in a nested Python loop. Full cells are resolved by
    prepared bulk predicates; only boundary candidates pay for intersections.
    Work is chunked so an elongated AOI cannot turn vectorization into an
    unbounded temporary-allocation spike.
    """
    row_values = np.asarray(rows, dtype=np.int64)
    col_values = np.asarray(cols, dtype=np.int64)
    if row_values.size == 0 or col_values.size == 0:
        return [], []

    shapely.prepare(region_in_grid_crs)
    cells_out: list[tuple[int, int, Any]] = []
    fractions_out: list[float] = []
    rows_per_chunk = max(1, _MAX_VECTOR_CANDIDATES // int(col_values.size))
    size = float(grid.cell_size_m)
    cell_area = size * size

    for start in range(0, int(row_values.size), rows_per_chunk):
        # The chunk boundary is this loop's cancellation point. Vectorising did
        # not remove the need for one: a metro bounding box is still hundreds of
        # thousands of cells, and a numpy call cannot be interrupted part-way,
        # so without this a cancel waits for the whole scan. Once per chunk is
        # cheaper than the per-row check it replaces and just as responsive —
        # `_MAX_VECTOR_CANDIDATES` already bounds how much work one chunk is.
        raise_if_aborted()
        row_chunk = row_values[start : start + rows_per_chunk]
        rr = np.repeat(row_chunk, col_values.size)
        cc = np.tile(col_values, row_chunk.size)
        min_x = float(grid.origin_x_m) + cc * size
        max_y = float(grid.origin_y_m) - rr * size
        cells = shapely.box(min_x, max_y - size, min_x + size, max_y)

        covered = shapely.covers(region_in_grid_crs, cells)
        intersects = shapely.intersects(region_in_grid_crs, cells)
        fractions = covered.astype(np.float64)
        boundary_idx = np.flatnonzero(~covered & intersects)
        if boundary_idx.size:
            intersections = shapely.intersection(
                cells[boundary_idx], region_in_grid_crs
            )
            fractions[boundary_idx] = shapely.area(intersections) / cell_area

        kept = np.flatnonzero(fractions > 0.0)
        cells_out.extend((int(rr[i]), int(cc[i]), cells[i]) for i in kept)
        fractions_out.extend(float(fractions[i]) for i in kept)

    return cells_out, fractions_out


__all__ = ["intersecting_grid_cells"]
