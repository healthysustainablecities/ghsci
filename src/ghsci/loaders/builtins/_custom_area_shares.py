"""The attribute names under which ``CustomAreasLoader`` stores an area's cell shares
and whether its file overlaps.

A module of its own so the indicator kernels that read them (``indicators/builtins/
custom_areas.py``) import names, not the loader and the raster code behind it, which
would put that code, and the cache catalogue it reaches, into every indicator's code
identity.
"""

from __future__ import annotations

CELL_AREA_SHARES_ATTRIBUTE = "cell_area_shares"
"""``{str(cell id): share}``: the geodesic share of each grid cell's area inside the
area, for the cells with any (ADR 0021)."""

CELL_PEOPLE_SHARES_ATTRIBUTE = "cell_people_shares"
"""``{str(cell id): share}``: the share of each grid cell's people inside the area,
P(cell ∩ area) ÷ P(cell) measured on the source pixels as the region's share is
(``_grid_allocation.pixel_people_fractions``), for the cells with any. Stored under the GHSCI method (``population_border_cells == "share"``)
only."""

FILE_OVERLAPS_ATTRIBUTE = "file_overlaps"
"""On every area of a file in which some pair of areas overlaps: their colours would
stack, so the map draws outlines, and a destination or intersection counts in every area
that covers it (a file of districts and their barrios counts each barrio's edges in the
barrio). A pair overlaps when the polygonal part of its intersection, in the metric CRS,
is more than ``OVERLAP_MIN_WIDTH_M`` (10 m) wide on average, ``2 × area ÷ perimeter``:
neighbours digitised a few metres apart along a shared edge leave a strip that thin
however long the edge, so they still tile and count each point once; a nested area is
as wide as itself, whatever its size beside the file. Pairs that only touch never
overlap. Two identical areas always overlap, however thin: geometry cannot tell them
apart, so the seeded draw would depend on row order."""

__all__ = [
    "CELL_AREA_SHARES_ATTRIBUTE",
    "CELL_PEOPLE_SHARES_ATTRIBUTE",
    "FILE_OVERLAPS_ATTRIBUTE",
]
