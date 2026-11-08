"""The attribute names under which ``CustomAreasLoader`` stores an area's cell shares.

A module of its own so the indicator kernels that read them (``indicators/builtins/
custom_areas.py``) import two names, not the loader and the raster code behind it, which
would put that code, and the cache catalogue it reaches, into every indicator's code
identity.
"""

from __future__ import annotations

CELL_AREA_SHARES_ATTRIBUTE = "cell_area_shares"
"""``{str(cell id): share}``: the geodesic share of each grid cell's area inside the
area, for the cells with any (ADR 0021)."""

CELL_PEOPLE_SHARES_ATTRIBUTE = "cell_people_shares"
"""``{str(cell id): share}``: the share of each grid cell's people inside the area,
measured as the region's share is (``boundary_shares``), for the cells with any."""

__all__ = ["CELL_AREA_SHARES_ATTRIBUTE", "CELL_PEOPLE_SHARES_ATTRIBUTE"]
