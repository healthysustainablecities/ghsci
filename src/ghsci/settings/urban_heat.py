"""The urban-heat section: the heat vulnerability index and its inputs (ADR 0019).

Every project measures it, as every project measures green space: there is no switch.
The resolver wires the method into every heat loader, and the year into
``HeatSeasonLoader``, which decides the season the others read.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class UrbanHeatConfig(BaseModel):
    """Urban heat vulnerability from satellite imagery."""

    model_config = _CONFIG

    # Both run legacy's method (ADR 0025): ``legacy_ee`` on Earth Engine, legacy's own
    # data; ``legacy_open`` formula for formula on open copies of it.
    method: Literal["legacy_ee", "legacy_open"] = Field(
        default="legacy_ee",
        title="Method",
        json_schema_extra={
            "x-ui": {
                "advanced": True,
                "enumNames": [
                    "Legacy method on Earth Engine",
                    "Legacy method on open data",
                ],
            }
        },
    )
    """The Earth Engine method needs the server's Earth Engine credential."""

    year: int | None = Field(
        default=None,
        ge=2017,
        le=2100,
        title="Season year",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Empty: the latest hot season that has ended, up to the target year."""
