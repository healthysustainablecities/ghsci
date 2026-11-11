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

__all__ = [
    "CELL_AREA_SHARES_ATTRIBUTE",
    "CELL_PEOPLE_SHARES_ATTRIBUTE",
]
