"""The custom-area terms the report and the API share with the kernels: names only,
no computation, so a reader of results need not import the kernel module."""

from __future__ import annotations

from typing import Literal

AreasShortfall = Literal["overlap", "border_cells_whole", "partial"]
"""Why the areas' people do not add up to the region's (``areas_shortfall``). Above the
region's: the file's areas overlap, so people in shared parts count in each. Below it:
the region counts every grid cell touching it whole (legacy GHSCI 4.16's
``population_border_cells == "whole"``), so it holds people no area does; or the areas
leave part of the region out."""

__all__ = ["AreasShortfall"]
