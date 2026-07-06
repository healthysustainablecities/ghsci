"""Typed config for the population raster-grid PROCESSING knobs.

The population *source* (upload / auto-fetch dataset) lives in
``sources.population`` (a ``SourceSelection``); this section carries the
operator-facing *grid-processing* knobs — how raster pixels become grid cells,
and the per-cell value filter. Field names match ``RasterGridLoaderParams`` so
the resolver threads them by a single ``model_dump()`` spread — the same wiring
channel as ``sample_points`` / ``open_space`` (one pattern, every filterable
layer). Source identity (``fetch`` / ``source_path``) stays on the source
selection and is merged separately.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ghsci.settings.threshold import Threshold

_CONFIG = ConfigDict(extra="forbid")


class PopulationConfig(BaseModel):
    """Operator-facing population grid-processing knobs (cell construction + the
    per-cell value filter). The dataset source is configured separately on
    ``sources.population``."""

    model_config = _CONFIG

    grid_method: Literal["raster_pixels", "metric_regular"] = "raster_pixels"
    """Grid construction strategy. ``raster_pixels`` (default): one cell per
    raster pixel — native, fast, lossless. ``metric_regular``: a uniform
    ``grid_size_m`` metric fishnet with area-weighted (mass-conserving) cells,
    comparable across regions."""

    grid_size_m: float | None = Field(
        default=None, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Cell size in metres for ``grid_method="metric_regular"`` (ignored
    otherwise). A common default is 100 m. Advanced setting."""

    grid_crs: str | None = Field(
        default=None, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Metric CRS the ``metric_regular`` fishnet is built in. Optional — unset
    falls back to the region's auto-picked local UTM zone. Advanced setting."""

    round_value: bool = Field(
        default=False, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """When ``True``, store ``round(raw)`` whole-person counts instead of raw
    fractional values. Advanced setting."""

    threshold: Threshold = Field(
        default=Threshold(), json_schema_extra={"x-ui": {"advanced": True}}
    )
    """VISUALISATION filter: hide grid cells with fewer than ``value`` people from
    the population MAPS (Explore choropleth + results density). It never touches
    the data — the curated grid, all indicator results, and the region/
    neighbourhood aggregates keep every cell (so aggregations stay unbiased). Off
    by default. Advanced setting."""


__all__ = ["PopulationConfig"]
