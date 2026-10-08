"""Typed config for the population VALUE knobs (rounding + display filter).

The population *source* (upload / auto-fetch dataset) lives in
``sources.population`` (a ``SourceSelection``); the analysis lattice the
values land on is the project-level ``aggregation`` section
(``ghsci.settings.aggregation``). What remains here are the operator-facing
per-value knobs: ``round_value`` (threaded to ``RasterGridLoaderParams`` by
the resolver spread alongside the aggregation section) and ``threshold`` (a
pure display filter, deliberately NOT threaded — see its docstring).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from ghsci.settings.threshold import Threshold

_CONFIG = ConfigDict(extra="forbid")


class PopulationConfig(BaseModel):
    """Operator-facing population value knobs. The dataset source is configured
    separately on ``sources.population``; the analysis lattice on the
    project-level ``aggregation`` section."""

    model_config = _CONFIG

    round_value: bool = Field(
        default=False, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Store ``round(raw)`` whole-person counts on a raster-pixel grid. Legacy
    GHSCI's grid (``aggregation.method="legacy_grid"``) always stores whole
    people; the allocated grids reject rounding because it breaks
    conservation."""

    threshold: Threshold = Field(
        default=Threshold(), json_schema_extra={"x-ui": {"advanced": True}}
    )
    """VISUALISATION filter: hide grid cells with fewer than ``value`` people from
    the population MAPS (Explore choropleth + results density). It never touches
    the data — the curated grid, all indicator results, and the region/
    neighbourhood aggregates keep every cell (so aggregations stay unbiased). Off
    by default. Advanced setting.

    **This field is NOT threaded to the loader.**
    ``RasterGridLoaderParams.threshold`` has the same name and IS an ingest-time
    cell drop, so it reads as if this forwarded to it. It does not:
    ``apply_resolution.raster_grid_params`` spreads this section with
    ``exclude={"threshold"}``, and the resolver strips a stale ``threshold``
    out of ``sources.population.params`` too. Anything reasoning about what
    changes the *built* grid (an idempotency key, a staleness fingerprint)
    must leave this field out, or a display toggle forces a re-ingest."""


__all__ = ["PopulationConfig"]
