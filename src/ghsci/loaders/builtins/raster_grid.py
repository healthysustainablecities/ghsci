"""``RasterGridLoader`` — raster values → analysis-grid cells.

The loader supports raster-native pixels, an origin-anchored regular metric
fishnet, and a registered content-addressed canonical lattice. All modes share
the same source validation, decoded-value rules, NoData policy, and cell-write
contract; metric and off-frame canonical redistribution share one
coverage-fraction allocator.

**What this loader does NOT do**:

- Multi-tile mosaicking → out of scope; use a future utility that
  builds a single COG from tiles before passing to this loader.
- Aggregation directly into upstream administrative polygons → out of scope; use a future
  ``RasterZonalLoader`` (deferred) or call ``exactextract``
  directly.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci._hashing import sha256_file, tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._grid_registry import (
    GridDefinition,
    get_grid,
    registered_grids,
)
from ghsci.loaders.builtins._population_dataset_registry import (
    get_population_dataset,
)
from ghsci.loaders.builtins._population_fetch import (
    PopulationFetchSpec,
    resolve_fetch_product,
)
from ghsci.loaders.builtins._raster_grid_canonical import (
    certification_mismatch,
    emit_canonical_grid_columnar,
)
from ghsci.loaders.builtins._raster_grid_membership import (
    lattice_cell_area_km2,
    stamp_planar_fractions,
)
from ghsci.loaders.builtins._raster_grid_resample import resampled_source
from ghsci.loaders.builtins._raster_grid_strategies import (
    emit_metric_regular_grid_columnar,
)
from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.filters import FeatureFilter, ThresholdFilter
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    ExternalFileReport,
    LoaderContext,
    ResolvedSource,
)
from ghsci.settings.threshold import Threshold
from ghsci.spatial.lattice import Lattice, cell_square
from ghsci.storage.ids import FeatureId, FeatureTypeId

_LOG = logging.getLogger("ghsci.loaders.raster_grid")


class RasterGridLoaderParams(BaseModel):
    """Validated input for ``RasterGridLoader``.

    The selected ``grid_method`` defines cell geometry and identity. Every mode
    emits EPSG:4326 ``grid_cell`` features plus numeric observations, with
    analysis-boundary weighting stored separately from the full-cell value.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_path: str | None = None
    """Path to the GeoTIFF (or any rasterio-readable raster). Single
    file only — multi-tile mosaicking is out of scope (deferred
    follow-up: a utility that produces a mosaicked COG).

    Optional: leave unset and provide ``fetch`` to auto-download the
    population raster for the AOI (Mode B). ``resolve_runtime_params``
    injects the downloaded local path into ``source_path`` before the
    rest of the pipeline runs."""

    fetch: PopulationFetchSpec | None = None
    """Population auto-fetch intent (Mode B). Mutually exclusive with an
    uploaded ``source_path`` at config time; the loader resolves it to a
    local clipped GeoTIFF at run time. Population-specific (GHSL /
    WorldPop) — generic raster uses just set ``source_path``."""

    fetch_cache_dir: str | None = None
    """Resolver-injected: directory for cached fetched rasters
    (``DeploymentConfig.cache.dir / 'population'``). Required when
    ``fetch`` is set."""

    fetch_cache_catalog_path: str | None = None
    """Resolver-injected: the shared Tier-1 artifact catalog (SQLite) path, so
    Mode-B downloads land as leased, budgeted artifacts through the same
    ``get_or_build_cached_at`` discipline as the OSM extract. ``None`` (tests,
    catalog-less runs) falls back to the plain filesystem primitive. A
    declared field because ``derive`` re-validates ``ctx.params`` under
    ``extra="forbid"`` — every resolver-injected key must exist here."""

    fetch_cache_enabled: bool = True
    """Resolver-injected mirror of ``DeploymentConfig.cache.enabled`` for the
    Mode-B fetch path, which runs before ``LoaderContext`` exists."""

    fetch_country_alpha2: str | None = None
    """Resolver-injected: project ISO 3166-1 alpha-2 country code, used to
    select WorldPop's per-country raster."""

    fetch_request: dict[str, Any] | None = None
    """Injected by ``source_selector_params``: the area (``bbox``), country and
    neighbouring countries a fetch asks for, from the resolved region. It names
    the source before it is downloaded; the reuse key leaves it out (the file is
    the source part)."""

    fetch_resolved: dict[str, Any] | None = None
    """Injected by ``resolve_runtime_params`` after a fetch: the product the request
    resolved to (provider, variant, the vintage actually fetched, release, certified
    dataset, projection flag — see ``resolve_fetch_product``). Provenance records
    this rather than the request, and the loader identity follows it, so requests
    that resolve to the same product are the same input."""

    feature_type_id: str
    """Pre-registered ``feature_type.id`` for ``grid_cell``."""

    region_record_ref: str = "project_region"
    """``source_record_ref`` of the upstream region feature whose
    polygon clips the raster."""

    analysis_region_record_ref: str | None = None
    """``source_record_ref`` of the **unbuffered analysis region** — the polygon that
    defines what is analytically inside the study area.

    Everything analytical is measured against it: each cell's
    ``analysis_region_overlap_fraction``, the ``spatial_containment`` edge, and
    therefore all regional grouping and population weighting. When
    ``region_record_ref`` points at a buffered *acquisition* polygon (the normal
    case), this stays on ``project_region``. ``None`` means "same as
    ``region_record_ref``" — an unbuffered project."""

    band: int = 1
    """1-indexed raster band carrying the value to attribute. Most
    rasters are single-band; multi-band rasters (e.g. NDVI time
    series) target a specific band."""

    attribute_key: str = "raster_value"
    """Observation ``attribute_key`` to attach to each pixel's
    value. Configurable so the same loader works for different
    raster products: ``"population_total"`` for GHS-POP,
    ``"elevation_m"`` for DEM, ``"ndvi"`` for vegetation index,
    etc."""

    unit: str = "raster_unit"
    """Observation ``unit``. Configurable per raster product (e.g.
    ``"people"``, ``"metres"``, ``"index_-1_to_1"``)."""

    nodata: float | None = None
    """Override the raster's embedded NoData value. ``None``
    (default) honours the raster's own metadata. What happens to a NoData pixel is
    ``nodata_policy``'s decision, not this field's."""

    nodata_policy: Literal["zero", "error", "missing"] = "error"
    """What a NoData pixel *means* — a property of the **source product**, not a
    universal rule. NoData can mark ocean or outside-model-coverage (no people there),
    but it can equally mark missing or corrupted data (unknown people there), and those
    are not the same claim.

    - ``"error"`` (default, safe): a NoData pixel contributing to a cell with positive
      analysis-region overlap fails ingestion. Forces the operator to state what their
      raster's NoData means instead of inheriting a guess.
    - ``"zero"``: NoData means zero population. Valid **only** where the product's
      documentation says so — cite it in the preset. The shipped population presets
      set this.
    - ``"missing"``: NoData means unknown. The cell is emitted with a *null* population
      observation, which makes the regional aggregate raise rather than quietly
      understate itself.

    Under ``"zero"`` and ``"missing"`` the cell is still **emitted**, with its
    containment edge. Silently dropping it is not equivalent to a zero-population cell:
    a dropped cell also vanishes from the choropleth, from the region's containment
    descendants, and from the grid-grain density results."""

    pixel_inclusion: Literal["intersect", "centroid"] = "intersect"
    """How to decide which pixels are "in" the region.

    - ``"intersect"`` (default): every pixel whose geometry has
      non-empty intersection with the region polygon is emitted.
      Combine with ``min_intersection_pct`` to filter boundary
      pixels.
    - ``"centroid"``: only pixels whose centroid falls inside the
      region polygon are emitted. Faster (point-in-polygon vs
      polygon-intersection) but excludes boundary pixels even when
      most of the pixel is inside the region. Legacy GHSCI 4.16 keeps
      every cell that intersects the region (``_04``, ``ST_Intersects``),
      as ``"intersect"`` does.
    """

    min_intersection_pct: float | None = None
    """When set (0.0–1.0), drop pixels whose **acquisition**-region intersection covers
    less than this fraction of the pixel's area. Only meaningful when
    ``pixel_inclusion="intersect"``.

    This is an *acquisition-side* filter — it decides which pixels are worth
    vectorising at all — and it is **not** a boundary-weighting rule. Analytical
    boundary treatment is fractional and automatic: every emitted cell carries
    ``attributes_json["analysis_region_overlap_fraction"]`` and contributes its
    population in proportion to it. Do not reach for this field expecting the old
    all-or-nothing 10% membership test. Legacy GHSCI's is the methodology's
    ``grid_cell_min_inside``, which leaves a cell ingested but drops it from the
    grid indicators."""

    threshold: Threshold = Threshold()
    """Minimum-value filter on the cell's stamped value (the
    ``attribute_key`` observation, e.g. ``population_total``). Applied in
    the ingestion Filter phase (``loaders/filters.py``), NOT during the
    pixel read — the grid is built complete, then sub-threshold cells are
    dropped. ``enabled=False`` (default) keeps every cell."""

    round_value: bool = False
    """Raster-pixel compatibility option. When ``True``, emit ``round(raw)``.
    Other grid methods reject it because rounding before or after fractional
    allocation changes conservation."""

    resample_m: float | None = None
    """``raster_pixels`` only: before its pixels become cells, resample the raster
    with GDAL's ``sum`` onto a lattice of this cell size (metres) in
    ``resample_crs`` — legacy GHSCI's population grid (``_raster_grid_resample``).
    Threaded from ``aggregation.resample_m``. Counts only."""

    resample_crs: str | None = None
    """Resolver-injected: the project's ``metric_crs``, the CRS ``resample_m``
    resamples into. ``None`` falls back to the analysis region's auto-picked UTM
    zone (``resolve_metric_crs``), which is the CRS the buffer is built in then."""

    analysis_planar_fraction: bool = Field(
        default=False,
        # Left out of every dump while off, so the stored parameters and the
        # fingerprint of every project that does not ask for it stay as they were.
        exclude_if=lambda value: not value,
    )
    """Stamp each cell with ``analysis_region_planar_fraction``: the share of its planar
    area, in the CRS the grid is built in, that lies inside the analysis region (see
    ``_raster_grid_membership``). The geodesic ``analysis_region_area_fraction`` stays as
    it is. The resolver sets it from ``grid_cell_min_inside`` of the methodology, which
    drops the cells under that share (legacy GHSCI: 10 %) from every grid indicator."""

    planar_cell_area: bool = Field(
        default=False,
        # Left out of every dump while off, as ``analysis_planar_fraction`` is.
        exclude_if=lambda value: not value,
    )
    """Stamp ``area_km2`` with the PLANAR area of the lattice cell, in the CRS the grid is
    built in (``w * h / 10^6`` for a ``w`` by ``h`` metre cell, legacy GHSCI's
    ``ST_Area(geom) / 10^6``), instead of the area of its footprint on the ellipsoid. A
    lattice with no metric cell (a geographic raster's pixels) keeps the geodesic area. The
    resolver sets it from ``cell_area`` of the methodology."""

    exact_cell_bounds: bool = Field(
        default=False,
        # Left out of every dump while off, as ``analysis_planar_fraction`` is.
        exclude_if=lambda value: not value,
    )
    """Stamp each cell with ``cell_bounds_m`` (``[minx, miny, maxx, maxy]``) and
    ``cell_bounds_crs``: its exact box in the CRS the grid is built in, ``c + col * a``
    and ``f + row * e`` from the raster's transform, which is what GDAL writes for a
    pixel (and what legacy GHSCI's population grid holds). Raster pixels only, resampled
    or native and projected; any other grid keeps no bounds. The resolver sets it from
    ``cell_bounds`` of the methodology."""

    grid_method: Literal["raster_pixels", "metric_regular", "canonical"] = (
        "raster_pixels"
    )
    """Grid construction strategy — how ``grid_cell`` features are derived from the
    raster.

    ``"raster_pixels"`` (default): each raster pixel is one ``grid_cell``. Cells
    inherit the raster's native tessellation (~100 m × ~88 m at 28° latitude for
    GHS-POP in EPSG:54009 World Mollweide). One read pass, no separate grid
    construction, exact pixel values — fast and lossless. With ``resample_m`` the
    pixels are those of the raster resampled the way legacy GHSCI does it.

    ``"metric_regular"``: build a regular ``grid_size_m × grid_size_m`` fishnet over
    the region in a metric CRS, then assign each cell the **area-weighted** sum of
    the raster pixels it covers. A uniform, mass-conserving analysis grid decoupled
    from the raster's resolution — useful when you want square metric cells of a
    fixed size, comparable across regions and rasters. Requires ``grid_size_m`` +
    ``grid_crs``.

    NOTE: this does **not** reproduce the legacy GHSCI grid. Legacy (``main``, since
    v4.15) resamples the clipped raster with GDAL's ``sum`` onto 100 m cells in the
    project CRS, on a lattice GDAL anchors at the clip's corner. A fishnet differs in
    three ways: its cells are anchored at the CRS origin, its weights are exact
    coverage fractions where GDAL's are approximate, and nothing is rounded.
    ``raster_pixels`` with ``resample_m`` reproduces legacy (``_raster_grid_resample``).
    (Legacy up to v4.14 used ``Resampling.nearest`` on a GDAL-chosen ~104.63 m lattice,
    which lost ~8.7 % of the population; see ``settings/examples.py``.)

    ``"canonical"``: allocate onto the registered, content-addressed lattice named by
    ``active_grid_name`` (ADR 0002 — World Mollweide, 100 m for ``g1``). Unlike the other
    two, cell identity is a property of the **earth**: ``cell_key`` survives a product
    swap, a vintage bump and a CRS change, where ``px_{row}_{col}`` re-keys on all three.
    Congruent sources take the exact integer block-sum path; other north-up sources take
    the coverage-fraction path, with conservation and per-cell placement audits.
    """

    active_grid_name: str | None = None
    """Registry NAME of the canonical lattice (e.g. ``"g1_mollweide_100m"``). Required
    by — and only valid for — ``grid_method="canonical"``.

    Transport field: the value is owned by the project-level ``aggregation`` section
    (``ghsci.settings.aggregation``) and threaded here by the resolver's
    ``model_dump()`` spread. It has to be declared even though the loader could look
    it up itself, because ``RasterGridLoaderParams`` is ``extra="forbid"`` and the
    spread would otherwise fail validation.

    The name resolves to a ``GridDefinition`` whose ``grid_id`` digest is stamped on
    every emitted cell, so the identity lives in the data rather than in a hash an
    operator had to paste correctly."""

    dataset_id: str | None = None
    """Certified population product identity. Required for canonical mode."""

    value_semantics: Literal["count", "density"] | None = None
    """Meaning of the raster values. Allocated grids accept extensive counts only."""

    grid_size_m: float | None = None
    """Cell size in metres for ``grid_method="metric_regular"`` (ignored otherwise).
    Smaller = more cells (and runtime). 100 m is the common analysis default
    (and the legacy GHSCI v0 default)."""

    grid_crs: str | None = None
    """Metric CRS the ``metric_regular`` fishnet is built in (ignored otherwise).
    Optional: when unset, the region's auto-picked local UTM zone is used
    (``resolve_metric_crs`` — the same fallback every other derived layer uses).
    Set an equal-area / near-equal-area projection to override. (Distinct from
    ``SamplePointLoaderParams.grid_crs``, which is the CRS the cells are *stored*
    in.)"""

    validate_as_cog: bool = True
    """When ``True`` (default), validate the source raster is a
    well-formed Cloud-Optimized GeoTIFF (COG) before reading
    pixels. Catches non-COG inputs at apply-time rather than at
    runtime — non-COG rasters may be readable but lose the
    overview / tiled-read performance the rest of the pipeline
    assumes for large inputs.

    Set ``False`` for casual / dev workflows where the source
    isn't a production COG (e.g., synthetic test fixtures, ad-hoc
    GeoTIFFs from external pipelines). Always ``True`` for
    production population-grade rasters.

    Implementation: rio-cogeo's ``cog_validate`` (strict=False
    by default — issues warnings rather than rejecting older COG
    profiles)."""

    stac_metadata: dict[str, Any] | None = None
    """Optional authoritative STAC asset metadata. Canonical mode validates
    its ``proj:`` and ``raster:`` extension fields against the opened raster.
    Absence remains valid and is recorded as a provenance-completeness warning."""

    @model_validator(mode="after")
    def _validate_source_or_fetch(self) -> RasterGridLoaderParams:
        # At least one source must be present. (Post-fetch BOTH are set — the
        # hook injects source_path while fetch stays — so this is "at least
        # one", not "exactly one".)
        if self.source_path is None and self.fetch is None:
            raise ValueError(
                "RasterGridLoader requires either 'source_path' (an uploaded / "
                "server-side raster) or 'fetch' (auto-download spec); neither "
                "was provided."
            )
        return self

    @model_validator(mode="after")
    def _validate_band_and_grid(self) -> RasterGridLoaderParams:
        if self.band < 1:
            raise ValueError(f"band must be >= 1; got {self.band!r}")
        if self.resample_m is not None:
            if self.grid_method != "raster_pixels":
                raise ValueError(
                    "resample_m applies only to grid_method='raster_pixels' (it "
                    f"resamples the pixels that become cells); got {self.grid_method!r}."
                )
            if self.resample_m <= 0:
                raise ValueError(f"resample_m must be > 0; got {self.resample_m!r}")
            if self.value_semantics != "count":
                raise ValueError(
                    "resample_m sums pixel values onto new cells, which is valid for "
                    "counts only: set value_semantics='count' on the population source."
                )
        if self.min_intersection_pct is not None and not (
            0.0 <= self.min_intersection_pct <= 1.0
        ):
            raise ValueError(
                "min_intersection_pct must be in [0.0, 1.0]; "
                f"got {self.min_intersection_pct!r}"
            )
        if self.pixel_inclusion == "centroid" and self.min_intersection_pct is not None:
            raise ValueError(
                "min_intersection_pct is only meaningful with "
                "pixel_inclusion='intersect' (centroid mode is binary "
                "in/out by definition)."
            )
        if self.grid_method == "metric_regular":
            if self.grid_size_m is None or self.grid_size_m <= 0:
                raise ValueError(
                    "grid_method='metric_regular' requires grid_size_m "
                    f"to be a positive float; got {self.grid_size_m!r}. "
                    "A common default is 100 m."
                )
            if self.value_semantics != "count":
                raise ValueError(
                    "grid_method='metric_regular' requires value_semantics='count'; "
                    "fractional sum is valid for extensive counts, not densities, "
                    "continuous fields, or categories."
                )
            # grid_crs is optional: unset → the region's auto-picked local UTM
            # zone (resolve_metric_crs), matching every other derived layer.
            if self.round_value:
                raise ValueError(
                    "grid_method='metric_regular' does not support round_value=True: "
                    "rounding source pixels before fractional allocation changes the "
                    "conserved total."
                )
            if (
                self.pixel_inclusion != "intersect"
                or self.min_intersection_pct is not None
            ):
                raise ValueError(
                    "pixel_inclusion/min_intersection_pct apply only to "
                    "grid_method='raster_pixels'; metric_regular fishnet membership is "
                    "defined by its complete lattice."
                )
        if self.grid_method == "canonical":
            if self.active_grid_name is None:
                raise ValueError(
                    "grid_method='canonical' requires active_grid_name — the name of the "
                    f"lattice to allocate onto. Registered: {sorted(registered_grids())}."
                )
            # Fail at config time, not after the raster read: an unknown name is a typo
            # or a rolled-back registry, and either way there is nothing to allocate to.
            # KeyError would escape pydantic uncaught — it only wraps ValueError.
            try:
                get_grid(self.active_grid_name)
            except KeyError as exc:
                raise ValueError(str(exc.args[0])) from None
            if self.threshold.enabled:
                raise ValueError(
                    "grid_method='canonical' does not support an ingestion threshold. "
                    "Canonical feature content is required to be dataset-independent, so "
                    "the cell value is not stamped into attributes_json — the Filter "
                    "phase would find nothing to compare and silently fall back to its "
                    "on_missing policy instead of thresholding. Curated canonical grids "
                    "are complete by contract; filter for VISUALISATION downstream "
                    "(settings.population.threshold)."
                )
            if self.dataset_id is None:
                raise ValueError(
                    "grid_method='canonical' requires dataset_id from a certified preset "
                    "or an explicit 'custom:<content-digest>' operator declaration."
                )
            try:
                certification = get_population_dataset(self.dataset_id)
            except KeyError as exc:
                raise ValueError(str(exc.args[0])) from None
            if self.value_semantics != "count":
                raise ValueError(
                    "grid_method='canonical' Phase 2 requires "
                    f"value_semantics='count'; got {self.value_semantics!r}. Density "
                    "requires a governed denominator surface and is deferred."
                )
            if certification.value_semantics != self.value_semantics:
                raise ValueError(
                    f"dataset {self.dataset_id!r} is certified as "
                    f"{certification.value_semantics!r}, not {self.value_semantics!r}."
                )
            if certification.certification_kind == "builtin":
                if self.band not in certification.allowed_bands:
                    raise ValueError(
                        f"dataset {self.dataset_id!r} permits bands "
                        f"{certification.allowed_bands}, got band={self.band}."
                    )
                if self.nodata_policy != certification.nodata_policy:
                    raise ValueError(
                        f"dataset {self.dataset_id!r} certifies "
                        f"nodata_policy={certification.nodata_policy!r}; got "
                        f"{self.nodata_policy!r}."
                    )
            if self.round_value:
                raise ValueError(
                    "grid_method='canonical' does not support round_value=True: "
                    "post-allocation rounding breaks population conservation."
                )
            if (
                self.pixel_inclusion != "intersect"
                or self.min_intersection_pct is not None
            ):
                raise ValueError(
                    "grid_method='canonical' requires pixel_inclusion='intersect' and "
                    "min_intersection_pct=None; canonical lattice membership is complete."
                )
            if self.grid_size_m is not None or self.grid_crs is not None:
                raise ValueError(
                    "grid_size_m/grid_crs are not valid for grid_method='canonical'; "
                    "the registered grid owns its CRS and grain."
                )
        elif self.active_grid_name is not None:
            raise ValueError(
                f"active_grid_name={self.active_grid_name!r} is set but "
                f"grid_method={self.grid_method!r} ignores it. Set "
                "grid_method='canonical' to allocate onto that lattice, or drop "
                "active_grid_name — a silently ignored grid name is how a project ends up "
                "believing it is on the canonical grid when it is not."
            )
        elif self.stac_metadata is not None:
            raise ValueError(
                "stac_metadata is currently validated and persisted only by "
                "grid_method='canonical'; providing it to another mode would silently "
                "discard authoritative provenance."
            )
        return self


def _raster_spatial_metadata(source_path: str) -> dict[str, Any]:
    """STAC-shaped footprint keys for the raw-zone inventory row.

    Per ``05_DATA_PIPELINE.md`` "Per-asset metadata (STAC alignment)", the
    ``crs`` / ``bbox`` / ``gsd`` / ``resolution`` template lives on
    ``file_asset.metadata_json`` — so recording it here is a data change, not
    a schema change, and the Data page can show the raster's footprint
    without re-opening the file.

    ``bbox`` is emitted in EPSG:4326 because that is both the STAC contract
    and what MapLibre can draw; a footprint in native metres would be
    unusable. Best-effort throughout: an unreadable or headerless raster must
    still get an inventory row, so every failure yields ``{}``.
    """
    import math

    try:
        import rasterio
        from rasterio.warp import transform_bounds

        with rasterio.open(source_path) as ds:
            res_x, res_y = (abs(float(v)) for v in ds.res)
            meta: dict[str, Any] = {}
            if ds.crs is None:
                meta["resolution"] = f"{res_x:g} × {res_y:g}"
                return meta
            west, south, east, north = ds.bounds
            meta["crs"] = str(ds.crs)
            meta["bbox"] = [
                round(float(v), 6)
                for v in transform_bounds(ds.crs, "EPSG:4326", west, south, east, north)
            ]
            if ds.crs.is_geographic:
                # ponytail: nominal GSD from 1° ≈ 111320 m at the equator, scaled
                # by the footprint's centre latitude. STAC defines gsd as
                # *nominal*, so the approximation is in spec; swap in a geodesic
                # computation if a caller ever needs metre-accurate values.
                centre_lat = math.radians((float(south) + float(north)) / 2)
                meta["gsd"] = round(res_x * 111_320 * math.cos(centre_lat), 2)
                meta["resolution"] = f"{res_x:g}° × {res_y:g}°"
            else:
                meta["gsd"] = round(res_x, 4)
                meta["resolution"] = f"{res_x:g} × {res_y:g} {ds.crs.linear_units}"
            return meta
    except Exception:  # noqa: BLE001 — provenance is best-effort, never a gate
        _LOG.warning("could not read spatial metadata from %s", source_path)
        return {}


def _lattice_cover_bbox(
    bbox: tuple[float, float, float, float], grid: Any
) -> tuple[float, float, float, float]:
    """A lon/lat box holding every cell of ``grid`` that touches ``bbox``, and one more
    cell on each side.

    The lattice is square in ITS OWN CRS, so the cells that touch a box are those inside
    its bounds in that CRS, rounded out to whole cells. Falls back to the box widened by
    two cells' worth of degrees where the lattice has no valid image of that area (the
    edge of the Mollweide world)."""
    import math

    from pyproj import Transformer

    to_grid = Transformer.from_crs("EPSG:4326", grid.crs, always_xy=True)
    to_lonlat = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)
    cell = float(grid.cell_size_m)
    min_x, min_y, max_x, max_y = to_grid.transform_bounds(*bbox, densify_pts=21)
    ox, oy = float(grid.origin_x_m), float(grid.origin_y_m)
    x0 = ox + (math.floor((min_x - ox) / cell) - 1) * cell
    y0 = oy + (math.floor((min_y - oy) / cell) - 1) * cell
    x1 = ox + (math.ceil((max_x - ox) / cell) + 1) * cell
    y1 = oy + (math.ceil((max_y - oy) / cell) + 1) * cell
    west, south, east, north = to_lonlat.transform_bounds(
        x0, y0, x1, y1, densify_pts=21
    )
    if all(math.isfinite(v) for v in (west, south, east, north)) and (
        west < east and south < north
    ):
        return west, south, east, north
    pad = 2.0 * cell / 111_000.0  # degrees of latitude; generous in longitude too
    return bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad


class RasterGridExpectations(ExpectationSet):
    """At least one cell + one observation, else the run is empty
    (region doesn't intersect raster, or filter is too strict).
    The relationship floor is independent: buffered acquisition cells outside the
    analysis region intentionally have no containment edge."""

    expected_min_features: int = 1
    expected_min_observations: int = 1
    expected_min_relationships: int = 1


@source_loader(
    provider="derived",
    integration_role="raster_grid",
    upstream_loaders=["region"],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    produces_feature_types=["grid_cell"],
    produces_relationship_kinds=["spatial_containment"],
    parameters=RasterGridLoaderParams,
    expectation_set=RasterGridExpectations,
)
class RasterGridLoader:
    """Allocate a raster onto the configured analysis grid and emit cells,
    observations, and analysis-region containment edges."""

    @staticmethod
    def build_filters(params: dict[str, Any]) -> list[FeatureFilter]:
        """Filter phase: drop cells whose value (stamped under ``attribute_key``,
        e.g. ``population_total``) is below the configured threshold. Off by
        default — the grid is complete unless an operator enables it."""
        p = RasterGridLoaderParams.model_validate(params)
        if not p.threshold.enabled:
            return []
        # Raster-pixel compatibility mode compares the same rounded value that was
        # stamped. Other allocation modes reject round_value because it breaks
        # conservation.
        return [
            ThresholdFilter(p.attribute_key, p.threshold, round_value=p.round_value)
        ]

    @classmethod
    def prefetch_source(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        cache_dir: Path | None = None,
        cache_catalog_path: Path | None = None,
        cache_enabled: bool = True,
        pinned: Mapping[str, ResolvedSource] | None = None,
        force_refresh: bool = False,
    ) -> None:
        """Warm the population fetch cache ahead of this loader's serial slot.

        Downloads the file the loader will read, held to the project's pin: a
        refetch that serves other bytes is refused here, by name, before it
        lands in the cache (``single_flight`` inside the fetcher makes a
        concurrent loader call join this download instead of re-issuing it).
        No-op for uploads or missing fetch specs.
        """
        planned = cls.source_selector_params(params, upstreams)
        if planned.get("fetch_request"):
            pin = (pinned or {}).get("")
            cls._download(
                planned,
                force_refresh=force_refresh,
                expected_sha256=None if pin is None else pin.identity_sha256,
            )

    @staticmethod
    def _fetch_area(
        params: dict[str, Any], aoi: Any
    ) -> tuple[tuple[float, float, float, float], float]:
        """``(bbox, reach_m)``: the lon/lat box the fetched raster must cover, and how far
        past the region (in metres, for the neighbouring-country lookup) the cells reach.

        A cell is allocated from its whole footprint and the cells that touch the region
        reach past it, so the fetch has to cover them, not just the region.

        * canonical grid: the cells that touch a region are exactly those inside its
          bounds IN THE LATTICE CRS, rounded out to whole cells (plus one to spare), so
          that is what is fetched. A margin in ground metres cannot do this: Mollweide
          is equal-area, not conformal, so a "1 km" cell is about 17 % taller than that
          at 60 degrees north and a metre margin stopped short of the cells that touch.
        * Fishnet: it is rotated against lon/lat, so its cells reach by the diagonal: 1.5
          sides past the region, in ground metres.
        * ``raster_pixels``: one cell per pixel, nothing to reach for.
        """
        west, south, east, north = (float(c) for c in aoi.bounds)
        bbox = (west, south, east, north)
        method = params.get("grid_method", "raster_pixels")
        if method == "canonical" and params.get("active_grid_name"):
            grid = get_grid(str(params["active_grid_name"]))
            return (
                _lattice_cover_bbox(bbox, grid),
                1.5 * float(grid.cell_size_m),
            )
        return bbox, 0.0

    @staticmethod
    def _fetch_margin_m(params: dict[str, Any]) -> float:
        """How far past the region (in ground metres) the AOI is buffered before the
        fetch area is derived: only a fishnet reaches that way (see ``_fetch_area``)."""
        if params.get("grid_method") == "metric_regular" and params.get("grid_size_m"):
            return 1.5 * float(params["grid_size_m"])
        return 0.0

    @classmethod
    def source_selector_params(
        cls, params: dict[str, Any], upstreams: dict[str, Any]
    ) -> dict[str, Any]:
        """The params that name the source, without downloading it: a ``fetch``
        gains its ``fetch_request`` (the area and countries it asks for, from the
        resolved region), which is what ``source_selector`` keys on, so the
        project's pin is found before anything is fetched.

        An explicit ``source_path`` (an upload) wins over a preset's fetch spec;
        leaving the spec in params would let the manifest claim the file had
        been downloaded."""
        if params.get("source_path"):
            return {k: v for k, v in params.items() if k != "fetch"}
        fetch = params.get("fetch")
        if not fetch:
            # Neither source nor fetch: the param validator already rejected
            # this at apply time — defend in depth, let the empty-source path
            # raise its own clear error downstream.
            return params

        from ghsci.loaders.builtins._population_countries import countries_reaching
        from ghsci.loaders.builtins._upstreams import (
            region_aoi_country_alpha2,
            region_aoi_polygon,
        )

        cache_dir = params.get("fetch_cache_dir")
        if not cache_dir:
            raise ValueError(
                "RasterGridLoader fetch requires 'fetch_cache_dir' (injected by "
                "the resolver from DeploymentConfig.cache.dir); none provided."
            )

        region = upstreams.get("region")
        if region is None:
            raise ValueError(
                "RasterGridLoader population fetch requires the region upstream "
                "to resolve the AOI bbox; none provided."
            )
        # Population fetch uses the same region the grid will be vectorized
        # against. With a project buffer, the resolver points ``region_record_ref``
        # at ``project_region_buffered`` so Explore can show raw buffered
        # population/grid coverage; result reporting is scoped separately via
        # ``analysis_region_record_ref``.
        # A cell is allocated from ITS WHOLE footprint, and the cells that touch the
        # region reach past it: with no buffer, or one smaller than the grain, the cells
        # on the edge hung off the clip and failed ("extends beyond the source raster's
        # extent"). The fetch area follows the grid, not the buffer (``_fetch_area``).
        aoi = region_aoi_polygon(
            region,
            prefer_buffered=params.get("region_record_ref")
            == "project_region_buffered",
            margin_m=cls._fetch_margin_m(params),
        )
        if aoi is None:
            raise ValueError(
                "RasterGridLoader population fetch could not derive an AOI bbox "
                "from the resolved region."
            )
        bbox, reach_m = cls._fetch_area(params, aoi)
        spec = PopulationFetchSpec.model_validate(fetch)
        country_alpha2 = params.get("fetch_country_alpha2")
        if country_alpha2 is None and spec.provider == "worldpop":
            country_alpha2 = region_aoi_country_alpha2(region, prefer_buffered=False)
        # WorldPop is one raster per country, NoData outside the border: a region that
        # reaches a border needs the neighbour's raster too, or the far side is zeros.
        also_countries: list[str] = []
        if spec.provider == "worldpop":
            also_countries = countries_reaching(aoi, reach_m=reach_m)
        return {
            **params,
            "fetch_request": {
                "bbox": list(bbox),
                "country_alpha2": country_alpha2,
                "also_countries": also_countries,
            },
        }

    @classmethod
    def resolve_runtime_params(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Mode B: when no ``source_path`` is configured but a ``fetch`` spec
        is, download the population raster for the resolved region's AOI into
        the fetch cache and inject ``source_path`` — so the source hook, COG
        check and ``derive`` then run exactly as for an uploaded file.

        No-op when ``source_path`` is already set (Mode A / upload). Runs after
        the region upstream resolves and before the runner resolves the source,
        mirroring OsmLoader's ``aoi_bbox`` injection. Fetched files are plain
        clipped GeoTIFFs, so COG validation is disabled for them.

        ``force_refresh`` (the per-apply 'refresh sources' intent) drives the
        fetch spec's ``force_refetch`` so a refresh re-downloads the raster
        (the population cache otherwise reuses it across applies).
        """
        planned = cls.source_selector_params(params, upstreams)
        if not planned.get("fetch_request"):
            return planned
        return cls._download(planned, force_refresh=force_refresh)

    @staticmethod
    def _download(
        params: dict[str, Any],
        *,
        force_refresh: bool,
        expected_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Fetch the file ``params['fetch_request']`` asks for and inject its
        path; with ``expected_sha256`` (the pin) only that copy is kept."""
        from ghsci.loaders.builtins._population_fetch import (
            _FETCH_DATASET_IDS,
            fetch_population_raster,
            worldpop_countries,
        )

        _FETCH_DATASET_ID_SET = frozenset(_FETCH_DATASET_IDS.values())
        cache_dir = params["fetch_cache_dir"]
        request = params["fetch_request"]
        spec = PopulationFetchSpec.model_validate(params["fetch"])
        if force_refresh:
            # A 'refresh sources' apply bypasses the population cache too.
            spec = spec.model_copy(update={"force_refetch": True})
        country_alpha2 = request["country_alpha2"]
        also_countries = list(request["also_countries"])
        catalog_path = params.get("fetch_cache_catalog_path")
        report: dict[str, Any] = {}
        local_path = fetch_population_raster(
            spec,
            tuple(request["bbox"]),
            country_alpha2,
            Path(cache_dir),
            also_countries=also_countries,
            cache_catalog_path=Path(catalog_path) if catalog_path else None,
            cache_enabled=bool(params.get("fetch_cache_enabled", True)),
            report=report,
            expected_sha256=expected_sha256,
        )
        product = resolve_fetch_product(spec)
        if spec.provider == "worldpop":
            # The countries consulted, minus any WorldPop publishes no raster for
            # (the fetch leaves a neighbour like that out and names it).
            missing = list(report.get("countries_without_product", ()))
            product["countries"] = [
                iso3
                for iso3 in worldpop_countries(country_alpha2, also_countries)
                if iso3 not in missing
            ]
            if missing:
                product["countries_without_product"] = missing
        return {
            **params,
            "source_path": str(local_path),
            "validate_as_cog": False,
            "fetch_resolved": product,
            # The product the fetch chose is what the run is certified and cited as
            # (WorldPop's "unconstrained" is a different release than the preset's).
            **(
                {"dataset_id": product["dataset_id"]}
                if params.get("dataset_id") in _FETCH_DATASET_ID_SET
                else {}
            ),
        }

    @staticmethod
    def key_params(params: dict[str, Any]) -> dict[str, Any]:
        """What of ``params`` the reuse key reads: not the fetch request, which
        only names the source (its file is the source part)."""
        return {k: v for k, v in params.items() if k != "fetch_request"}

    @staticmethod
    def _source_file(params: dict[str, Any]) -> Path:
        """The raster file the run reads (downloaded or uploaded): it must exist
        and be one file."""
        source_path = params.get("source_path")
        if not source_path:
            raise KeyError(
                "RasterGridLoader: no 'source_path' in params — for a fetch source, "
                "resolve_runtime_params must run first to download + inject the "
                "local path; for an upload, source_path is required. The runner "
                "needs the file's content to gate ingestion-run reuse safely."
            )
        src = Path(source_path)
        if not src.exists():
            raise FileNotFoundError(
                f"RasterGridLoader: source_path {src!s} does not exist; cannot "
                "compute the content identity that gates safe ingestion-run "
                "reuse. Fix the path or remove the prior succeeded "
                "ingestion_run before retrying."
            )
        if not src.is_file():
            raise ValueError(
                f"RasterGridLoader: source_path {src!s} is not a file; multi-tile "
                "rasters are not yet supported by RasterGridLoader; provide a "
                "single GeoTIFF or build a mosaic/VRT before ingestion."
            )
        return src

    @classmethod
    def source_selector(cls, params: dict[str, Any]) -> dict[str, str]:
        """The one source part: a fetch is named by what it asks for (the
        product and the area, from ``fetch_request``), so its pin is found
        before it is downloaded; an upload by its bytes (it is staged under a
        new name on every apply)."""
        if params.get("fetch"):
            request = params.get("fetch_request")
            if not request:
                raise ValueError(
                    "RasterGridLoader: the fetch request is not planned yet "
                    "(source_selector_params runs first)"
                )
            from ghsci.loaders.builtins._population_fetch import (
                bbox_key,
                fetch_revision,
            )

            product = resolve_fetch_product(
                PopulationFetchSpec.model_validate(params["fetch"])
            )
            return {
                "": tagged_digest(
                    "population_fetch_v1",
                    str(fetch_revision(product["provider"])),
                    product["dataset_id"],
                    str(product["year"]),
                    bbox_key(tuple(request["bbox"])),
                    str(request["country_alpha2"]),
                    ",".join(request["also_countries"]),
                )
            }
        return {"": tagged_digest("upload", sha256_file(cls._source_file(params)))}

    @classmethod
    def resolve_source_with_context(
        cls,
        params: dict[str, Any],
        *,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
        source_update_mode: SourceUpdateMode,
        pinned: Mapping[str, ResolvedSource],
    ) -> dict[str, ResolvedSource]:
        """The file the run reads, as ``resolve_runtime_params`` left it: its
        SHA-256 is its identity (and what keeps it in the cache). A pinned file
        must still be the pinned copy; one that is not (the service moved after
        the copy left the cache) fails by name (``SourcePinUnavailable``), and
        the pin stays. A new copy reaches a pinned project only through the
        update check."""
        from ghsci.loaders.pins import SourcePinUnavailable

        selector = cls.source_selector(params)[""]
        digest = sha256_file(cls._source_file(params))
        pin = pinned.get("")
        if pin is not None:
            if pin.identity_sha256 != digest:
                raise SourcePinUnavailable(
                    "Population",
                    "the copy this project was prepared from is no longer "
                    f"served (SHA-256 {pin.identity_sha256}, now {digest})",
                )
            return {"": pin}
        provider, url, dataset_id = "upload", None, params.get("dataset_id")
        if params.get("fetch"):
            from ghsci.loaders.builtins._population_fetch import product_url

            request = params["fetch_request"]
            spec = PopulationFetchSpec.model_validate(params["fetch"])
            provider = spec.provider
            url = product_url(
                spec,
                tuple(request["bbox"]),
                request["country_alpha2"],
                request["also_countries"],
            )
            dataset_id = resolve_fetch_product(spec)["dataset_id"]
        return {
            "": ResolvedSource(
                source_key=selector,
                provider=provider,
                source_uri=url or "upload",
                identity_sha256=digest,
                content_sha256=digest,
                resolved_at=datetime.now(UTC),
                metadata={
                    "dataset_id": dataset_id,
                    "url": url,
                    "replaced_in_place": False,
                },
            )
        }

    @staticmethod
    def external_file_reports(params: dict[str, Any]) -> list[ExternalFileReport]:
        """Raw-zone inventory entry for the raster the loader reads.

        Called by the runner with the post-``resolve_runtime_params`` params,
        so Mode B (auto-fetch) reports the downloaded local clip — the file
        the grid was actually vectorised from — with the fetch intent
        (provider/year) preserved in the metadata.
        """
        from pathlib import Path

        source_path = params.get("source_path")
        if not source_path:
            return []
        # Footprint/CRS/GSD read from the raster itself, so the inventory can
        # answer "where does this cover, in what CRS" without a second open.
        metadata: dict[str, Any] = _raster_spatial_metadata(str(source_path))
        fetch = params.get("fetch")
        if fetch is not None:
            # The product this file IS (a file is shared by every request that resolves
            # to it), not the year a project happened to ask for.
            resolved = params.get("fetch_resolved")
            metadata["fetch"] = (
                dict(resolved)
                if resolved is not None
                else {"provider": PopulationFetchSpec.model_validate(fetch).provider}
            )
        return [
            ExternalFileReport(
                path=Path(source_path), format="geotiff", metadata_json=metadata
            )
        ]

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        """Compatibility row view of the authoritative columnar recipe."""
        return self.derive_columnar(ctx, upstreams).materialize()

    @staticmethod
    def _certified(
        params: RasterGridLoaderParams, source_content_sha256: str | None
    ) -> bool:
        """Whether the raster is PROVEN to be ``dataset_id``: the fetch built it from
        that product, or it was checked against the dataset's certification (CRS and
        pixel size) or, for an operator-declared dataset, its SHA-256.

        The canonical grid refuses a raster that fails the check; the other methods read
        any raster, and citing a dataset the file was never checked against (a census
        raster under the upload preset, cited as GHS-POP) would be a false citation."""
        if params.dataset_id is None:
            return False
        if params.fetch_resolved is not None:
            # The fetch proves only the product it fetched: a preset naming another
            # dataset (an upload preset given a WorldPop fetch) is not that dataset.
            fetched: str = params.fetch_resolved["dataset_id"]
            return params.dataset_id == fetched
        if params.dataset_id.startswith("custom:"):
            return (
                source_content_sha256 is not None
                and params.dataset_id.removeprefix("custom:") == source_content_sha256
            )
        if params.source_path is None:
            return False
        import rasterio
        from rasterio.errors import RasterioError

        try:
            certification = get_population_dataset(params.dataset_id)
            if (
                certification.expected_crs is None
                and certification.expected_resolution is None
            ):
                return False  # promises nothing about the file: nothing to prove
            with rasterio.open(params.source_path) as src:
                mismatch = certification_mismatch(
                    certification, str(src.crs), src.transform
                )
        except (KeyError, ValueError, OSError, RasterioError):
            return False
        return mismatch is None

    @staticmethod
    def _population_source(
        params: RasterGridLoaderParams, source_content_sha256: str | None
    ) -> dict[str, Any]:
        """What this run read, as resolved, for every grid method (the canonical
        allocation manifest carries the same facts next to its audit): the dataset, whether
        the raster is proven to be it, and for a fetch the product it resolved to.

        The REQUEST (the year the project asked for) is deliberately not recorded here: a
        run is reused whenever the bytes it read recur, so anything about the request
        written on it would be stale after the next target-year change that resolves to
        the same product. The Data page sets the vintage used against the project's own
        target year when it shows it."""
        block: dict[str, Any] = {
            "dataset_id": params.dataset_id,
            "certified": RasterGridLoader._certified(params, source_content_sha256),
        }
        resolved = params.fetch_resolved
        if resolved is not None:
            block["fetch"] = dict(resolved)
            block["warnings"] = [
                *(
                    [f"{resolved['year']} is a projection, not an observation"]
                    if resolved["projection"]
                    else []
                ),
                *(
                    f"WorldPop publishes no raster for {iso3}: its part of the "
                    "region reads as unpopulated"
                    for iso3 in resolved.get("countries_without_product", ())
                ),
            ]
        return block

    def derive_columnar(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> ColumnarCuratedBatch:
        """Columnar derive for every supported grid construction strategy."""
        from ghsci.loaders.builtins._raster_grid_core import (
            iterate_pixels_vectorized_columnar,
        )

        params = RasterGridLoaderParams.model_validate(ctx.params)
        (
            feature_type_id,
            region_polygon_4326,
            region_id,
            analysis_region_polygon_4326,
            analysis_region_id,
        ) = self._validated_region_inputs(ctx, params, upstreams)
        if params.grid_method == "canonical":
            details_json: dict[str, Any] = {}
            batch = emit_canonical_grid_columnar(
                ctx,
                params,
                region_polygon_4326,
                feature_type_id,
                region_id,
                analysis_region_polygon_4326=analysis_region_polygon_4326,
                analysis_region_id=analysis_region_id,
                details_out=details_json,
            )
            self._assert_one_active_grid_attributes(
                params, batch.features.attributes_json
            )
        elif params.grid_method == "metric_regular":
            batch = emit_metric_regular_grid_columnar(
                ctx,
                params,
                region_polygon_4326,
                feature_type_id,
                region_id,
                analysis_region_polygon_4326=analysis_region_polygon_4326,
                analysis_region_id=analysis_region_id,
            )
        else:
            with resampled_source(
                params, region_polygon_4326, analysis_region_polygon_4326
            ) as (pixel_params, resample_audit):
                batch = iterate_pixels_vectorized_columnar(
                    ctx,
                    pixel_params,
                    region_polygon_4326,
                    feature_type_id,
                    region_id,
                    analysis_region_polygon_4326=analysis_region_polygon_4326,
                    analysis_region_id=analysis_region_id,
                )
            if resample_audit is not None:
                batch.details_json["resample"] = resample_audit
                self._stamp_resampled_population_shares(
                    batch, params, analysis_region_polygon_4326
                )
        if params.analysis_planar_fraction:
            stamp_planar_fractions(
                batch.features.attributes_json,
                batch.features.geometry_wkb,
                analysis_region_polygon_4326,
                self._lattice_crs(
                    params, region_polygon_4326, analysis_region_polygon_4326
                ),
            )
        if params.planar_cell_area:
            self._stamp_planar_cell_area(batch.features.attributes_json, params)
        lattice = self._lattice(
            params, region_polygon_4326, batch.details_json.get("resample")
        )
        batch.details_json["lattice"] = {
            "crs": lattice.crs,
            "transform": list(lattice.transform),
        }
        if params.exact_cell_bounds:
            self._stamp_cell_bounds(batch.features.attributes_json, params, lattice)
        batch.details_json["population_source"] = self._population_source(
            params, ctx.source_content_sha256
        )
        return batch

    @staticmethod
    def _stamp_resampled_population_shares(
        batch: ColumnarCuratedBatch,
        params: RasterGridLoaderParams,
        analysis_region_polygon_4326: Any,
    ) -> None:
        """Restamp a resampled run's people shares on the ORIGINAL raster's pixels, in
        place: a resampled cell is many source pixels, so its share is
        ``population_shares``' P(cell ∩ region) ÷ P(cell) on them, as the canonical and
        metric grids' cells are. Every cell gets ``population_share_basis="pixels"``;
        only the split cells holding people are decoded and measured."""
        import numpy as np
        import rasterio
        import shapely

        from ghsci.loaders.builtins._grid_allocation import (
            is_split_with_people,
            population_shares,
        )
        from ghsci.loaders.builtins._raster_preflight import validate_raster_source
        from ghsci.roi._geometry import AnalysisRegionOverlap

        attributes = batch.features.attributes_json
        people = np.zeros(len(attributes), dtype="float64")
        if batch.observations is not None:
            for i, value in zip(
                batch.observations.feature_idx,
                batch.observations.value_numeric,
                strict=True,
            ):
                people[int(i)] = 0.0 if value is None else float(value)
        fractions = [float(a["analysis_region_area_fraction"]) for a in attributes]
        split = [
            i
            for i, fraction in enumerate(fractions)
            if is_split_with_people(fraction, float(people[i]))
        ]
        if split:
            with rasterio.open(params.source_path) as src:
                shares = population_shares(
                    list(
                        shapely.from_wkb(
                            [bytes(batch.features.geometry_wkb[i]) for i in split]
                        )
                    ),
                    [fractions[i] for i in split],
                    [float(people[i]) for i in split],
                    boundary_4326=AnalysisRegionOverlap(
                        analysis_region_polygon_4326
                    ).region,
                    src=src,
                    params=params,
                    source_profile=validate_raster_source(
                        src, band=params.band, source_path=str(params.source_path)
                    ),
                )
            for i, share in zip(split, shares, strict=True):
                attributes[i]["analysis_region_overlap_fraction"] = float(share)
        for attrs in attributes:
            attrs["population_share_basis"] = "pixels"

    @staticmethod
    def _lattice_cell_size(
        params: RasterGridLoaderParams,
    ) -> tuple[float, float] | None:
        """The ``(width, height)`` in metres of the grid's cells, or ``None`` when they are
        not metric boxes (a geographic raster's pixels)."""
        import rasterio

        from ghsci.loaders.builtins._grid_registry import get_grid

        if params.grid_method == "canonical":
            assert params.active_grid_name is not None  # params validator guarantees it
            size = get_grid(params.active_grid_name).cell_size_m
            return (size, size)
        if params.grid_method == "metric_regular":
            assert params.grid_size_m is not None  # params validator guarantees it
            return (params.grid_size_m, params.grid_size_m)
        if params.resample_m is not None:
            return (params.resample_m, params.resample_m)
        if params.source_path is not None:
            with rasterio.open(params.source_path) as src:
                if src.crs is not None and src.crs.is_projected:
                    width, height = src.res
                    return (float(width), float(height))
        return None

    @staticmethod
    def _lattice(
        params: RasterGridLoaderParams,
        region_polygon_4326: Any,
        resample_audit: dict[str, Any] | None,
    ) -> Lattice:
        """The lattice the cells' ``row`` and ``col`` index: the canonical grid's, the
        fishnet's (anchored at its CRS origin), the resampled raster's, or the source
        raster's own. Every strategy numbers its cells globally in it, and every
        lattice is north-up: ``validate_raster_source`` refuses a rotated, sheared or
        south-up source before any strategy reads it, the resample writes a north-up
        raster and a ``GridDefinition`` is north-up by construction."""
        import rasterio
        from pyproj import CRS

        grid = RasterGridLoader._grid_definition(params, region_polygon_4326)
        if grid is not None:
            size = grid.cell_size_m
            return Lattice(
                CRS.from_user_input(grid.crs).to_string(),
                (size, 0.0, grid.origin_x_m, 0.0, -size, grid.origin_y_m),
            )
        if resample_audit is not None:
            a, b, c, d, e, f = (float(v) for v in resample_audit["transform"])
            return Lattice(str(resample_audit["crs"]), (a, b, c, d, e, f))
        with rasterio.open(params.source_path) as src:
            t = src.transform
            return Lattice(src.crs.to_string(), (t.a, t.b, t.c, t.d, t.e, t.f))

    @staticmethod
    def _stamp_cell_bounds(
        attributes_json: Sequence[dict[str, Any]],
        params: RasterGridLoaderParams,
        lattice: Lattice,
    ) -> None:
        """``cell_bounds_m`` of every raster pixel cell from its projected lattice, in
        place."""
        from pyproj import CRS

        if (
            params.grid_method != "raster_pixels"
            or not CRS.from_user_input(lattice.crs).is_projected
        ):
            return  # not projected pixels: no box GDAL writes
        for attrs in attributes_json:
            attrs["cell_bounds_m"] = list(
                cell_square(lattice, attrs["row"], attrs["col"])
            )
            attrs["cell_bounds_crs"] = lattice.crs

    def _stamp_planar_cell_area(
        self, attributes_json: Sequence[dict[str, Any]], params: RasterGridLoaderParams
    ) -> None:
        """``area_km2`` of every cell from the lattice, in place; the geodesic area stays
        where the lattice has no metric cell."""
        size = self._lattice_cell_size(params)
        if size is None:
            return
        area = lattice_cell_area_km2(size)
        for attrs in attributes_json:
            attrs["area_km2"] = area

    @staticmethod
    def _grid_definition(
        params: RasterGridLoaderParams, region_polygon_4326: Any
    ) -> GridDefinition | None:
        """The canonical grid, or the fishnet in the CRS its strategy builds it in;
        ``None`` for a raster's own pixels."""
        from ghsci.roi._geometry import resolve_metric_crs

        if params.grid_method == "canonical":
            assert params.active_grid_name is not None  # params validator
            return get_grid(params.active_grid_name)
        if params.grid_method == "metric_regular":
            assert params.grid_size_m is not None  # params validator
            return GridDefinition(
                crs=resolve_metric_crs(region_polygon_4326, params.grid_crs),
                cell_size_m=params.grid_size_m,
            )
        return None

    @staticmethod
    def _lattice_crs(
        params: RasterGridLoaderParams,
        region_polygon_4326: Any,
        analysis_polygon_4326: Any,
    ) -> str:
        """The metric CRS the grid's cells are straight-sided boxes in.

        ``resample_crs`` (the project's ``metric_crs``) when the raster is resampled,
        ``grid_crs`` for a fishnet, the lattice's own CRS for a canonical grid, and the
        source raster's own for native pixels (a raster a project supplies already
        resampled into its CRS, as legacy's chain writes it). A geographic raster has no
        metric pixels: the project's CRS, else the region's UTM zone."""
        import rasterio
        from pyproj import CRS

        from ghsci.roi._geometry import resolve_metric_crs

        grid = RasterGridLoader._grid_definition(params, region_polygon_4326)
        if grid is not None:
            return str(CRS.from_user_input(grid.crs).to_string())
        if params.resample_m is None and params.source_path is not None:
            with rasterio.open(params.source_path) as src:
                if src.crs is not None and src.crs.is_projected:
                    return str(src.crs.to_string())
        return resolve_metric_crs(analysis_polygon_4326, params.resample_crs)

    def _validated_region_inputs(
        self,
        ctx: LoaderContext,
        params: RasterGridLoaderParams,
        upstreams: dict[str, Any],
    ) -> tuple[FeatureTypeId, Any, FeatureId, Any, FeatureId]:
        """Shared ``derive``/``derive_columnar`` prelude: the canonical-mode
        custom-dataset binding check, COG validation, and the acquisition /
        analysis region unwrap. Returns ``(feature_type_id,
        region_polygon_4326, region_id, analysis_region_polygon_4326,
        analysis_region_id)``."""
        if (
            params.grid_method == "canonical"
            and params.dataset_id is not None
            and params.dataset_id.startswith("custom:")
            and ctx.source_content_sha256 is not None
            and params.dataset_id.removeprefix("custom:") != ctx.source_content_sha256
        ):
            raise ValueError(
                "RasterGridLoader: custom dataset_id is not bound to the raster "
                "being ingested; its declared SHA-256 does not match the runner's "
                "source-content fingerprint."
            )
        if params.validate_as_cog:
            if params.source_path is None:
                raise ValueError(
                    "validate_as_cog=True requires source_path (the fetch "
                    "hook injects it before derive; a missing path here is a "
                    "wiring bug)"
                )
            self._validate_cog(params.source_path)

        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))
        region_result: LoaderRunResult = upstreams["region"]
        region_feat = _upstreams.region_feature(
            region_result, params.region_record_ref, loader_name="RasterGridLoader"
        )
        region_polygon_4326 = _upstreams.decode_wkb_hex(region_feat.geometry_wkb_hex)
        analysis_region_record_ref = (
            params.analysis_region_record_ref or params.region_record_ref
        )
        analysis_region_feat = (
            region_feat
            if analysis_region_record_ref == params.region_record_ref
            else _upstreams.region_feature(
                region_result,
                analysis_region_record_ref,
                loader_name="RasterGridLoader",
            )
        )
        analysis_region_polygon_4326 = (
            region_polygon_4326
            if analysis_region_feat.id == region_feat.id
            else _upstreams.decode_wkb_hex(analysis_region_feat.geometry_wkb_hex)
        )
        return (
            feature_type_id,
            region_polygon_4326,
            region_feat.id,
            analysis_region_polygon_4326,
            analysis_region_feat.id,
        )

    @staticmethod
    def _assert_one_active_grid_attributes(
        params: RasterGridLoaderParams, attributes: Sequence[dict[str, Any]]
    ) -> None:
        """Validate one canonical lattice without materializing columnar rows."""
        expected = get_grid(str(params.active_grid_name)).grid_id
        wrong = {
            str(attrs.get("grid_id"))
            for attrs in attributes
            if attrs.get("grid_id") != expected
        }
        if wrong:
            raise ValueError(
                f"RasterGridLoader: {len(wrong)} distinct grid_id value(s) other than "
                f"the requested {params.active_grid_name!r} ({expected}) were stamped on "
                f"emitted cells: {sorted(wrong)}. A batch mixing lattices would leave "
                "two grids current for the project and double-count every rollup."
            )

    @staticmethod
    def _validate_cog(source_path: str) -> None:
        """Validate the source is a well-formed COG via rio-cogeo's
        ``cog_validate``. Fails apply-time on non-COG inputs so
        downstream readers don't pay the slow-read tax.

        Strict=False (default): tolerates older COG profiles that
        emit warnings but are still readable. The runner re-raises
        as a user-visible error so the failure surfaces at apply
        rather than at first pixel-read."""
        from rio_cogeo.cogeo import cog_validate

        is_valid, errors, _warnings = cog_validate(source_path, quiet=True)
        if not is_valid:
            raise ValueError(
                f"RasterGridLoader: source_path {source_path!r} is not a "
                f"valid Cloud-Optimized GeoTIFF. Validator errors: "
                f"{errors!r}. Convert it first (gdal_translate -of COG in.tif "
                "out.tif, GDAL 3.1 or later) and use the converted file; "
                "validate_as_cog=False bypasses the check, but only for dev "
                "workflows: a large raster that is not tiled is slow to read."
            )


__all__ = [
    "RasterGridExpectations",
    "RasterGridLoader",
    "RasterGridLoaderParams",
]
