"""The lattice a grid's cells index: the CRS and geotransform their ``row`` and ``col``
attributes count in (ADR 0027).

The grid loader records it with its output, as ``batch_details_json["lattice"]``, so a
reader never has to infer it from the cells.
"""

from __future__ import annotations

from typing import NamedTuple

from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.ingestion_run import settled_at

Transform = tuple[float, float, float, float, float, float]


class Lattice(NamedTuple):
    """``crs`` (a string PROJ reads) and ``transform`` (affine ``a, b, c, d, e, f``,
    rows from the north): cell ``(row, col)`` is the pixel at that row and column."""

    crs: str
    transform: Transform


def cell_square(
    lattice: Lattice, row: int, col: int
) -> tuple[float, float, float, float]:
    """``(minx, miny, maxx, maxy)`` of cell ``(row, col)`` in the lattice's CRS. Grids
    are north-up (no rotation term), so the cell is that box exactly."""
    a, _, c, _, e, f = lattice.transform
    x0, x1 = c + col * a, c + (col + 1) * a
    y0, y1 = f + row * e, f + (row + 1) * e
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def grid_lattice(project_backend: ProjectBackend) -> Lattice | None:
    """The lattice of the grid in the store: the one the population slot's current run
    (the succeeded run that settled last) recorded; ``None`` before any grid. The slot
    is the grid's one source, whatever loader name the project configured for it."""
    runs = [
        run
        for source in project_backend.source_catalog.list()
        if source.slot_name == "population"
        for run in project_backend.ingestion_run.list_by_source(
            source.id, status="succeeded"
        )
    ]
    if not runs:
        return None
    current = max(runs, key=settled_at)
    manifest = project_backend.loader_manifest.get_manifest(str(current.id))
    recorded = manifest.batch_details_json.get("lattice") if manifest else None
    if recorded is None:
        return None
    a, b, c, d, e, f = (float(v) for v in recorded["transform"])
    return Lattice(str(recorded["crs"]), (a, b, c, d, e, f))
