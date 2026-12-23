"""Typed config for the project's aggregation support (the analysis lattice).

The aggregation support is the polygon layer every grid-grain result reports
on — the choropleth cells, the ``grid_cell`` grain of the indicator pyramid
(``sample_point ⊂ grid_cell ⊂ region``). It is a project-level choice,
independent of any single data source: population and every other gridded
source are *allocated onto it* (area-weighted, mass-conserving), which is why
these knobs live in their own section rather than under ``population`` where
they historically started (the grid was born as "how to grid GHS-POP").

A discriminated union keeps each method's knobs on its own variant, so
impossible states (a cell size under ``canonical``, a lattice name under
``metric_regular``) are unrepresentable rather than validated away.
Discriminator values keep the legacy ``grid_method`` strings so stored drafts
migrate by key moves alone (``settings/draft.py``), and field names keep the
``RasterGridLoaderParams`` wire names so the resolver threads them by one
``model_dump()`` spread plus a single ``method`` → ``grid_method`` rename.

Future variant, deliberately not built yet: ``method="zones"`` — user-uploaded
aggregation polygons (neighbourhoods, administrative areas) referencing an
uploaded file plus its id/name fields. The downstream pipeline binds sample
points to cells by spatial containment and walks stored relationships, so any
polygon support slots in; only deterministic feature identity is zones-specific
work.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ghsci.settings._base import CRSCode

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class RegularGridAggregation(BaseModel):
    """A uniform metric fishnet, built per project; shown in the UI only to a
    project that already uses it."""

    model_config = _CONFIG

    method: Literal["metric_regular"] = "metric_regular"
    """Uniform ``grid_size_m`` metric fishnet with area-weighted,
    mass-conserving allocation. Its geometry is independent of any source
    product."""

    grid_size_m: float = Field(default=100.0, gt=0)
    """Cell size in metres. The 100 m default matches the published GHSCI
    method; ADR 0002 records 250–300 m as already inside the MAUP-insensitive
    regime for population-weighted access indicators."""

    grid_crs: CRSCode | None = Field(
        default=None, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Metric CRS the fishnet is built in. Optional — unset falls back to the
    region's auto-picked local UTM zone. Advanced setting."""


class CanonicalGridAggregation(BaseModel):
    """The registered, content-addressed lattice of record (ADR 0002): the
    canonical grid, the project default (ADR 0021)."""

    model_config = _CONFIG

    method: Literal["canonical"]
    """Allocate onto the registered lattice named by ``active_grid_name`` —
    cell identity is a property of the earth, not of this raster or this
    project."""

    active_grid_name: str = "g1_mollweide_100m"
    """Name of the canonical lattice (the registry *name*, not the ``grid_id``
    digest: the digest is derived from the named definition and stamped on
    every emitted cell, so the data itself carries the identity and an operator
    never pastes a hash; the registry is append-only, so a name resolves to the
    same lattice forever). The ``g1`` Mollweide family is a resolution ladder —
    ``g1_mollweide_100m`` (default) to ``g1_mollweide_1000m`` in 100 m steps (ADR
    0009); coarser grains nest exactly in the 100 m cells, and ``GET
    /api/v1/catalog/grids`` lists what is registered."""


class LegacyGridAggregation(BaseModel):
    """Legacy GHSCI's population grid, opt-in for parity with legacy GHSCI 4.16.

    Legacy GHSCI 4.16 clips the population raster to the buffered region's bounds
    (whole source pixels), resamples it with GDAL's ``sum`` onto ``cell_size_m``
    squares in the project's ``metric_crs`` (the auto-picked UTM zone when that is
    unset), and stores each square's population as a whole number of people. The
    resolver hands the loader exactly that: ``raster_pixels`` with ``resample_m``
    and ``round_value=True``. Requires ``value_semantics="count"`` on the
    population source."""

    model_config = _CONFIG

    method: Literal["legacy_grid"]
    """Reproduce legacy GHSCI's population grid and its population figures."""

    cell_size_m: float = Field(default=100.0, gt=0)
    """Cell size in metres (legacy GHSCI's is 100)."""


class NativeGridAggregation(BaseModel):
    """The population product's own pixel lattice (published GHSCI v0's parity
    mode), shown in the UI only to a project that already uses it."""

    model_config = _CONFIG

    method: Literal["raster_pixels"]
    """One cell per source pixel — native and lossless, but the spatial
    support changes when the population product changes. This is the one
    method that couples the aggregation support to a source."""

    resample_m: float | None = Field(
        default=None,
        gt=0,
        # Left out of every dump while unset, so the drafts, freshness digests and
        # loader parameters of existing raster_pixels projects stay byte-identical.
        exclude_if=lambda value: value is None,
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Legacy GHSCI's population grid. When set, the population raster is first
    clipped to the buffered region's bounds (whole source pixels) and resampled
    with GDAL's ``sum`` onto a lattice of this cell size, in metres, in the
    project's ``metric_crs`` (the auto-picked UTM zone when that is unset); the
    resampled pixels then become the cells. The total is conserved, but each new
    cell blends several source pixels by approximate coverage. ``legacy_grid``
    is the way to ask for legacy's grid; this knob is its loader-level form.
    Requires ``value_semantics="count"`` on the population source. Unset
    (default): the source's own pixels."""


AggregationConfig = Annotated[
    LegacyGridAggregation
    | RegularGridAggregation
    | CanonicalGridAggregation
    | NativeGridAggregation,
    Field(discriminator="method"),
]


__all__ = [
    "AggregationConfig",
    "CanonicalGridAggregation",
    "LegacyGridAggregation",
    "NativeGridAggregation",
    "RegularGridAggregation",
]
