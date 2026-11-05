"""The urban-heat section: the heat vulnerability index and its inputs (ADR 0019).

Off by default, so a project fetches no satellite imagery unless it asks. The resolver
wires the region refs and the project's metric CRS into ``UrbanHeatLoader``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class UrbanHeatConfig(BaseModel):
    """Urban heat vulnerability from satellite imagery."""

    model_config = _CONFIG

    enabled: bool = Field(default=False, title="Measure urban heat")
    """Downloads a season of satellite images, so a run takes longer."""

    year: int | None = Field(
        default=None,
        ge=2017,
        le=2100,
        title="Season year",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Empty: the target year, or the year before if that hot season has not ended."""

    season: Literal["chelsa_tasmax", "fixed"] = Field(
        default="chelsa_tasmax",
        title="Hot season",
        json_schema_extra={
            "x-ui": {
                "advanced": True,
                "enumNames": ["Hottest four months", "Four months from a set month"],
            }
        },
    )
    """Read from the local climate, or fixed by the month below."""

    season_start_month: int = Field(
        default=6,
        ge=1,
        le=12,
        title="First month of a fixed season",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """A number from 1 to 12, used only with a fixed season."""

    # 1000 is the published scale.
    scale_m: float = Field(
        default=1000.0,
        ge=100,
        le=10000,
        title="Averaging square (m)",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Each input is averaged over squares of this side."""

    # ``min_max`` is the published method; ``robust`` is the 5th to 95th percentile.
    normalisation: Literal["min_max", "robust"] = Field(
        default="min_max",
        title="Scoring range",
        json_schema_extra={
            "x-ui": {
                "advanced": True,
                "enumNames": ["Lowest to highest", "Without the extremes"],
            }
        },
    )
    """Each input scores 0 to 100 over this range of the city's values."""

    # Under this share a square does not set the range, as a sliver of coast would; it
    # still scores.
    min_land_share: float = Field(
        default=0.5,
        ge=0,
        le=1,
        title="Minimum land",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Squares with less land than this share, from 0 to 1, do not set the range."""
