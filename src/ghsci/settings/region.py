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
    # Urban-centre clipping is configured via the ``urban_region`` source
    # slot (ProjectSources.urban_region), which the resolver wires through to
    # RegionLoader.urban_clip. There is intentionally no boolean flag here:
    # a bare flag can't carry the polygon path / layer / where the clip needs.


class RegionFromPlace(_RegionBase):
    kind: Literal["place"] = "place"
    query: str


class RegionFromBounds(_RegionBase):
    kind: Literal["bounds"] = "bounds"
    bbox: tuple[float, float, float, float]
    # A bounds region is always interpreted in EPSG:4326 (the v1 geometry
    # invariant): RegionLoader rejects a non-4326 bbox and the resolver never
    # forwards a CRS for bounds. For a region in another CRS use ``kind="file"``
    # (auto-reprojected). No ``crs`` knob here, so the user-facing model can't
    # promise something the loader silently ignores.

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
