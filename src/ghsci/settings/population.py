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

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci.settings.threshold import Threshold

_CONFIG = ConfigDict(extra="forbid")


class PopulationConfig(BaseModel):
    """Operator-facing population grid-processing knobs (cell construction + the
    per-cell value filter). The dataset source is configured separately on
    ``sources.population``."""

    model_config = _CONFIG

    grid_method: Literal["raster_pixels", "metric_regular", "canonical"] = (
        "metric_regular"
    )
    """Grid construction strategy. ``metric_regular`` (default): a uniform
    ``grid_size_m`` metric fishnet with area-weighted, mass-conserving population
    allocation. Its geometry is independent of the population product.
    ``raster_pixels``: one cell per source pixel — native and lossless, but its
    spatial support changes when the population product changes. ``canonical``:
    allocate onto the registered,
    content-addressed lattice named by ``active_grid_name`` (ADR 0002) — cell
    identity is a property of the earth, not of this raster or this project."""

    active_grid_name: str | None = Field(
        default=None, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Name of the canonical lattice to allocate onto (e.g.
    ``"g1_mollweide_100m"``). Required by — and only meaningful for —
    ``grid_method="canonical"``.

    This is the registry *name*, not the ``grid_id`` digest: the digest is derived
    from the named definition and stamped on every emitted cell, so the data itself
    carries the identity and an operator never pastes a hash. The registry is
    append-only, so a name resolves to the same lattice forever. Advanced setting."""

    grid_size_m: float | None = Field(
        default=100.0, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Cell size in metres for ``grid_method="metric_regular"``. The default is
    100 m. Canonical and raster-pixel modes clear this field because their own
    definitions own the grain."""

    grid_crs: str | None = Field(
        default=None, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Metric CRS the ``metric_regular`` fishnet is built in. Optional — unset
    falls back to the region's auto-picked local UTM zone. Advanced setting."""

    round_value: bool = Field(
        default=False, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Raster-pixel compatibility option: store ``round(raw)`` whole-person
    counts. Allocated grids reject it because rounding breaks conservation."""

    threshold: Threshold = Field(
        default=Threshold(), json_schema_extra={"x-ui": {"advanced": True}}
    )
    """VISUALISATION filter: hide grid cells with fewer than ``value`` people from
    the population MAPS (Explore choropleth + results density). It never touches
    the data — the curated grid, all indicator results, and the region/
    neighbourhood aggregates keep every cell (so aggregations stay unbiased). Off
    by default. Advanced setting.

    **This is the one field of this section that is NOT threaded to the loader.**
    ``RasterGridLoaderParams.threshold`` has the same name and IS an ingest-time
    cell drop, so the module-level "field names match" rule reads as if this
    forwarded to it. It does not: ``apply_resolution.raster_grid_params`` spreads
    this section with ``exclude={"threshold"}``, and the resolver strips a stale
    ``threshold`` out of ``sources.population.params`` too. Anything reasoning
    about what changes the *built* grid (an idempotency key, a staleness
    fingerprint) must leave this field out, or a display toggle forces a
    re-ingest."""

    @model_validator(mode="after")
    def _normalise_grid_size(self) -> Self:
        """Keep the grain field meaningful for exactly one grid strategy."""
        if self.grid_method == "metric_regular":
            if self.grid_size_m is None:
                self.grid_size_m = 100.0
        else:
            self.grid_size_m = None
        return self


__all__ = ["PopulationConfig"]
