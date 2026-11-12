"""The custom-area terms the report and the API share with the kernels: names only,
no computation, so a reader of results need not import the kernel module."""

from __future__ import annotations

from typing import Literal

AreasShortfall = Literal["overlap", "edge_slivers", "border_cells_whole", "partial"]
"""Why the areas' people do not add up to the region's (``AreaTotals.shortfall``).
Above the region's: the file's areas overlap, so people in shared parts count in each;
or, in a file not flagged as overlapping (under the 10 m width rule), thin slivers
along shared edges count their residents in both areas. Below it: the region counts every grid cell touching it whole (legacy GHSCI 4.16's
``population_border_cells == "whole"``), so it holds people no area does; or the areas
leave part of the region out."""

__all__ = ["AreasShortfall"]
