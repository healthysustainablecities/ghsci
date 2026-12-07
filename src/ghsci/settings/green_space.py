"""The green-space section: the annual Sentinel-2 NDVI behind large public green
space (ADR 0019).

Every project measures it. The resolver wires the region refs, the method and the
imagery year into ``NdviYearLoader``, and the threshold into ``GreennessLoader``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)

#: The methods whose NDVI layer Earth Engine computes (``ghsci.imagery.green_ee``).
EARTH_ENGINE_METHODS = frozenset({"legacy_ee", "legacy_ee_scl"})


class GreenSpaceConfig(BaseModel):
    """Green space from Sentinel-2 imagery."""

    model_config = _CONFIG

    # ``reviewed`` is the open-data pipeline; the other two run legacy's expression on
    # Earth Engine (``ghsci.imagery.green_ee``), with QA60 or SCL as the cloud mask.
    # ``legacy_ee`` is the default: ghsci gives legacy's figures (ADR 0023).
    method: Literal["reviewed", "legacy_ee", "legacy_ee_scl"] = Field(
        default="legacy_ee",
        title="Method",
        json_schema_extra={
            "x-ui": {
                "advanced": True,
                "enumNames": [
                    "Open data (no Google)",
                    "Legacy (Earth Engine)",
                    "Legacy, better cloud mask (Earth Engine)",
                ],
            }
        },
    )
    """The two Earth Engine choices need the server's Earth Engine credential. Legacy
    (Earth Engine) reproduces legacy's known defects, including no cloud masking for
    imagery from 2022-01-25 to 2024-02-27."""

    year: int | None = Field(
        default=None,
        ge=2017,
        le=2100,
        title="Imagery year",
    )
    """Empty: the target year, or the year before if it has not ended yet."""

    # 0.2 is the published threshold.
    ndvi_threshold: float = Field(
        default=0.2,
        ge=-1,
        le=1,
        title="Greenness threshold",
    )
    """Land counts as green at or above this vegetation index (NDVI)."""

    # Over the scene's whole tile (``eo:cloud_cover``); 90 is legacy's.
    max_scene_cloud_pct: float = Field(
        default=90.0,
        ge=0,
        le=100,
        title="Maximum cloud cover",
    )
    """Leaves out satellite images with at least this much cloud, in percent."""
