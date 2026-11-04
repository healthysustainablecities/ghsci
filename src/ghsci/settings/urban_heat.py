"""The urban-heat section: the satellite inputs behind the heat vulnerability index
(ADR 0019).

Off by default, so a project fetches no satellite imagery unless it asks. The resolver
wires the region refs and the project's metric CRS into ``UrbanHeatLoader``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class UrbanHeatConfig(BaseModel):
    """Urban heat from Landsat and Sentinel-2 imagery."""

    model_config = _CONFIG

    enabled: bool = False
    """Downloads a season of Landsat and Sentinel-2 images, so a run takes longer."""

    year: int | None = Field(default=None, ge=2017, le=2100)
    """Empty: the target year, or the year before if that hot season has not ended."""

    season: Literal["chelsa_tasmax", "fixed"] = "chelsa_tasmax"
    """The hottest four months of the local climate, or four months chosen here."""

    season_start_month: int = Field(default=6, ge=1, le=12)
    """With a fixed season: its first month."""

    scale_m: float = Field(default=1000.0, ge=100, le=10000)
    """Each layer is averaged over squares of this side, in metres (published 1000)."""
