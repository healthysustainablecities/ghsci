"""Region definition (analytical scope) — tagged union over ``kind``."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _RegionBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RegionFromFile(_RegionBase):
    kind: Literal["file"] = "file"
    path: Path
    layer: str | None = None
    where: str | None = None
    intersect_with_urban_centre: bool = False


class RegionFromPlace(_RegionBase):
    kind: Literal["place"] = "place"
    query: str


class RegionFromBounds(_RegionBase):
    kind: Literal["bounds"] = "bounds"
    bbox: tuple[float, float, float, float]
    crs: str = "EPSG:4326"

    @model_validator(mode="after")
    def _bbox_ordered(self) -> RegionFromBounds:
        lon_min, lat_min, lon_max, lat_max = self.bbox
        if not (lon_min < lon_max and lat_min < lat_max):
            raise ValueError(
                "bbox must be (lon_min, lat_min, lon_max, lat_max) with "
                "lon_min < lon_max and lat_min < lat_max"
            )
        return self


RegionDefinition = Annotated[
    RegionFromFile | RegionFromPlace | RegionFromBounds,
    Field(discriminator="kind"),
]
