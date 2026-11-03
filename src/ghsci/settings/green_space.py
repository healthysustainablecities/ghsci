"""The green-space section: the annual Sentinel-2 NDVI behind large public green
space (ADR 0019).

Off by default, so a project fetches no satellite imagery unless it asks. The
resolver wires the region refs and the imagery year into ``GreennessLoader``.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class GreenSpaceConfig(BaseModel):
    """Green space from Sentinel-2 imagery."""

    model_config = _CONFIG

    enabled: bool = Field(default=False, title="Green space from imagery")
    """Computes the annual NDVI of every open space, grid cell and the region from
    Sentinel-2 imagery."""

    year: int | None = Field(
        default=None,
        ge=2017,
        le=2100,
        title="Imagery year",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """The year of the imagery. Empty: the project's target year, or the last
    complete year if the target year has not ended."""

    ndvi_threshold: float = Field(
        default=0.2,
        ge=-1,
        le=1,
        title="Green NDVI",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """The NDVI at or above which land counts as green (0.2, as published)."""

    max_scene_cloud_pct: float = Field(
        default=90.0,
        ge=0,
        le=100,
        title="Maximum scene cloud",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Scenes with at least this percentage of cloud over their whole tile are left
    out (90, as legacy)."""
