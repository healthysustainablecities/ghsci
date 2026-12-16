"""The lattice a grid's cells index: the CRS and geotransform their ``row`` and ``col``
attributes count in (ADR 0027).

The grid loader gives it with its squares, as ``CuratedWriteBatch.lattice``, and the
apply stores it with them (``GridLayers.record_grid``), so a reader never has to infer it from
the cells.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

Transform = tuple[float, float, float, float, float, float]


class Lattice(NamedTuple):
    """``crs`` (a string PROJ reads) and ``transform`` (affine ``a, b, c, d, e, f``,
    rows from the north): cell ``(row, col)`` is the pixel at that row and column."""

    crs: str
    transform: Transform

    @classmethod
    def of(cls, crs: Any, transform: Iterable[Any]) -> Lattice:
        """The lattice from its JSON form."""
        a, b, c, d, e, f = (float(v) for v in transform)
        return cls(str(crs), (a, b, c, d, e, f))


def cell_square(
    lattice: Lattice, row: int, col: int
) -> tuple[float, float, float, float]:
    """``(minx, miny, maxx, maxy)`` of cell ``(row, col)`` in the lattice's CRS. Grids
    are north-up (no rotation term), so the cell is that box exactly."""
    a, _, c, _, e, f = lattice.transform
    x0, x1 = c + col * a, c + (col + 1) * a
    y0, y1 = f + row * e, f + (row + 1) * e
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
