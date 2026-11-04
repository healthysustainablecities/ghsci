"""The green-space section: the annual Sentinel-2 NDVI behind large public green
space (ADR 0019).

Off by default, so a project fetches no satellite imagery unless it asks. The
resolver wires the region refs and the imagery year into ``GreennessLoader``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class GreenSpaceConfig(BaseModel):
    """Green space from Sentinel-2 imagery."""

    model_config = _CONFIG

    # The annual NDVI of every open space, grid cell and the region, from Sentinel-2.
    enabled: bool = Field(default=False, title="Measure green space")
    """Downloads a year of Sentinel-2 satellite images, so a run takes longer."""

    # ``legacy_ee`` is the exact replica of legacy's Earth Engine raster (ADR 0019).
    method: Literal["reviewed", "legacy_ee"] = Field(
        default="reviewed",
        title="Method",
        json_schema_extra={
            "x-ui": {"advanced": True, "enumNames": ["Reviewed", "Legacy replica"]}
        },
    )
    """Legacy replica repeats GHSCI's Earth Engine figures, known defects included."""

    year: int | None = Field(
        default=None,
        ge=2017,
        le=2100,
        title="Imagery year",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Empty: the target year, or the year before if it has not ended yet."""

    # 0.2 is the published threshold.
    ndvi_threshold: float = Field(
        default=0.2,
        ge=-1,
        le=1,
        title="Greenness threshold",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Land counts as green at or above this vegetation index (NDVI)."""

    # Over the scene's whole tile (``eo:cloud_cover``); 90 is legacy's.
    max_scene_cloud_pct: float = Field(
        default=90.0,
        ge=0,
        le=100,
        title="Maximum cloud cover",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Leaves out satellite images with at least this much cloud, in percent."""
