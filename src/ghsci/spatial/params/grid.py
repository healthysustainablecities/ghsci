from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, conint


class GridOptions(BaseModel):
    cell_size_m: conint(ge=1) = Field(
        default=100, description="Grid or raster resolution in meters."
    )
    # Deprecated: global compute CRS removed. Keep field for config compatibility but unused.
    compute_crs: str = Field(
        default="EPSG:3857",
        description="[DEPRECATED] Use per-indicator processing_crs.",
    )
    origin: Literal["corner", "center"] = Field(
        default="corner", description="Cell origin positioning in grid/raster outputs."
    )
