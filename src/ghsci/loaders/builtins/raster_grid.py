"""``RasterGridLoader`` — general-purpose raster → grid_cell features.

Per-pixel vectorization of any raster (population, DEM, NDVI, LST,
urban density, etc.) into ``grid_cell`` features whose geometry IS
the raster pixel polygon, plus per-cell observations carrying the
pixel's value.

**Single responsibility**: turn raster pixels into spatially-aligned
analytical cells. No artificial grid construction, no centroid
sampling, no CRS-distortion alignment gap. Cells = pixels — the
state-of-the-art pattern for raster-vector workflows in modern geo
stacks (rasterstats, exactextract, rioxarray, gdal_polygonize).

**What this loader does NOT do**:

- Multi-tile mosaicking → out of scope; use a future utility that
  builds a single COG from tiles before passing to this loader.
- Aggregation across pixels (zonal stats into upstream polygons that
  AREN'T raster pixels) → out of scope; use a future
  ``RasterZonalLoader`` (deferred) or call ``exactextract``
  directly.
- Tessellate a region into synthetic cells → use ``GridLoader`` for
  admin grids, sample-point bins, visualization grids unrelated to a
  raster.

The loader emits ``grid_cell`` features keyed by the raster's
``(row, col)`` pixel coordinates, so re-applies retire-and-replace
cleanly across runs.
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

import shapely.wkb
from pydantic import BaseModel, ConfigDict, model_validator

from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._population_fetch import PopulationFetchSpec
from ghsci.loaders.builtins._raster_grid_core import iterate_pixels
from ghsci.loaders.builtins._raster_grid_legacy import (
    emit_metric_regular_grid,
    emit_reprojected_pixel_grid,
)
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    ExternalFileReport,
    LoaderContext,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId


class RasterGridLoaderParams(BaseModel):
    """Validated input for ``RasterGridLoader``.

    Three-step pipeline driven by the parameters:

      1. **Read raster** at ``source_path``, selecting ``band``.
      2. **Clip to upstream region** — only pixels whose intersection
         with the region polygon meets ``min_intersection_pct``
         survive (or all that intersect, if filter is None).
      3. **Emit cells + observations** — each pixel becomes one
         ``grid_cell`` feature (geometry = pixel polygon, reprojected
         to EPSG:4326 for storage) plus one observation row carrying
         the pixel value with the configured ``attribute_key``.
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

    fetch_country_alpha2: str | None = None
    """Resolver-injected: project ISO 3166-1 alpha-2 country code, used to
    select WorldPop's per-country raster."""

    feature_type_id: str
    """Pre-registered ``feature_type.id`` for ``grid_cell``."""

    region_record_ref: str = "project_region"
    """``source_record_ref`` of the upstream region feature whose
    polygon clips the raster. Same convention as ``GridLoader``."""

    relationship_region_record_ref: str | None = None
    """Optional ``source_record_ref`` for the region relationship written for
    emitted cells. When ``region_record_ref`` points at a buffered acquisition
    polygon, this stays on ``project_region`` so downstream reporting can filter
    results back to the unbuffered analysis region. ``None`` means "same as
    ``region_record_ref``"."""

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
    (default) honours the raster's own metadata. Pixels at the
    NoData value emit no observation row (no cell either)."""

    pixel_inclusion: Literal["intersect", "centroid"] = "intersect"
    """How to decide which pixels are "in" the region.

    - ``"intersect"`` (default): every pixel whose geometry has
      non-empty intersection with the region polygon is emitted.
      Combine with ``min_intersection_pct`` to filter boundary
      pixels.
    - ``"centroid"``: only pixels whose centroid falls inside the
      region polygon are emitted. Faster (point-in-polygon vs
      polygon-intersection) but excludes boundary pixels even when
      most of the pixel is inside the region. Matches the legacy
      v0 ``urban_sample_point_count`` convention.
    """

    min_intersection_pct: float | None = None
    """When set (0.0–1.0), drop pixels whose region-intersection
    covers less than this fraction of the pixel's area. Reproduces
    the legacy ``ST_Area(intersection)/ST_Area(pixel) >= 0.1``
    filter. Only meaningful when ``pixel_inclusion="intersect"``.
    Each emitted cell carries
    ``attributes_json["area_intersection_pct"]`` regardless of
    whether the filter is active."""

    min_value_threshold: float | None = None
    """When set, drop pixels whose value (after optional rounding,
    see ``round_value``) is below the threshold. Default ``None``
    keeps every valid pixel.

    Legacy GHS-POP parity: ``min_value_threshold=1.0`` (matches
    ``pop_min_threshold: 1`` in legacy YAML — drops pixels with
    population < 1 person)."""

    round_value: bool = False
    """When ``True``, emit ``round(raw)`` as the observation value
    (and as the value compared against ``min_value_threshold``).
    Default ``False`` (modern: emit raw float).

    Legacy GHS-POP parity: set ``True`` (matches legacy's
    ``pop_est = round(raw_pixel_value)`` convention before the
    threshold filter)."""

    grid_method: Literal[
        "raster_pixels", "metric_regular", "raster_pixels_in_target_crs"
    ] = "raster_pixels"
    """Grid construction strategy. Selects how grid_cell features are
    derived from the raster.

    ``"raster_pixels"`` (default, modern v2): each raster pixel is one
    ``grid_cell``. Cells inherit the raster's native tessellation —
    typically ~100 m × ~88 m at 28° latitude for GHS-POP in
    EPSG:54009 (World Mollweide). Architecturally simpler: one read
    pass over the raster, no separate grid construction. Documented
    in CLAUDE.md as the canonical v2 choice.

    ``"metric_regular"`` (legacy GHSCI v0 parity): build a regular
    ``grid_size_m × grid_size_m`` fishnet over the urban polygon in
    the project's metric CRS, then assign population to each cell by
    **area-weighted** sum of intersecting raster pixels. Reproduces
    legacy ``_01_create_study_region.py``'s 100 m grid + legacy
    ``_05_compile_grid.py``'s area-weighted population assignment.

    When to pick which:

    - ``"raster_pixels"`` — modern, faster, fewer moving parts;
      density indicators land ~6–17 % over legacy due to the tighter
      pop × density correlation that legacy's metric grid produces.
    - ``"metric_regular"`` — legacy-leaning parity for population-
      weighted indicators (``pop_nh_*``, ``pop_walkability``).
      Requires ``grid_size_m`` and ``grid_crs`` to be set. v2-side
      fishnet origin (snap-to-grid_size_m), may diverge from
      legacy's exact origin.

    - ``"raster_pixels_in_target_crs"`` — TRUE legacy GHSCI v0
      mode. Reproject the raster to ``grid_crs`` via
      ``rasterio.warp.reproject`` (nearest-neighbor) BEFORE
      vectorizing pixels. This is exactly what
      legacy ``_04_create_population_grid.py`` does via
      ``gdal.Translate`` + ``raster2pgsql -t 1x1`` +
      ``ST_ConvexHull(rast)``. Pixel origins are determined by the
      raster reprojection grid (matches legacy exactly).
      Requires ``grid_crs``; ``grid_size_m`` is ignored (the
      reprojected raster's resolution is set by the reprojection
      algorithm, not by an explicit cell size).
    """

    grid_size_m: float | None = None
    """Cell size in metres, used only when
    ``grid_method="metric_regular"``. Legacy GHSCI v0 default is
    100 m. Reducing increases cell count (and runtime); 100 m matches
    the legacy 25-city study's reported counts."""

    grid_crs: str | None = None
    """Metric CRS the fishnet grid is constructed in, used only when
    ``grid_method="metric_regular"``. Should be an equal-area or
    near-equal-area projection appropriate for the project's region.
    Legacy GHSCI v0 picks per-region (e.g. EPSG:5635 for European
    cities). When unset in ``"metric_regular"`` mode, the loader
    falls back to the project's ``ProjectConfig.metric_crs``."""

    resampling_method: Literal[
        "nearest", "average", "bilinear", "cubic", "sum", "med", "mode"
    ] = "nearest"
    """``rasterio.warp.Resampling`` algorithm used when
    ``grid_method="raster_pixels_in_target_crs"`` reprojects the
    raster into ``grid_crs``. Ignored for the other ``grid_method``
    values (which don't reproject the raster itself).

    - ``"nearest"`` (default): each output pixel snaps to the closest
      input pixel's value. Fast; preserves discrete classifications
      (land-cover, categorical rasters). For continuous-value rasters
      like population, can concentrate / de-concentrate dense pixels
      depending on alignment — observed +8.9% on max cell-density vs
      legacy on Las Palmas.

    - ``"average"`` (smoother): each output pixel is the area-weighted
      mean of overlapping input pixels. Smooths the dense tail —
      reduces the high-density-cell over-count that drives
      pop_nh_pop_density divergence. Closer to legacy's PostGIS
      ``ST_SummaryStats(rast).sum`` behaviour when paired with
      density-per-area normalisation.

    - ``"sum"`` (raster sum): per-output-pixel sum of overlapping
      inputs. Use for raw counts (pop totals) when target resolution
      is COARSER than source.

    - ``"bilinear"`` / ``"cubic"``: spatial interpolation for
      smooth-surface rasters (elevation, NDVI).

    - ``"med"`` / ``"mode"``: robust to outliers (medians / most-
      common values).

    For population (GHS-POP, WorldPop), ``"average"`` is closest to
    legacy on Las Palmas (eliminates the +9% dense-tail bias).
    Default kept at ``"nearest"`` for backward-compat and because
    population at same source-to-target resolution rarely needs
    smoothing.
    """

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
    def _validate_band_and_threshold(self) -> RasterGridLoaderParams:
        if self.band < 1:
            raise ValueError(f"band must be >= 1; got {self.band!r}")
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
                    "Legacy GHSCI v0 default is 100 m."
                )
            if self.grid_crs is None:
                raise ValueError(
                    "grid_method='metric_regular' requires grid_crs "
                    "to be set explicitly (an equal-area metric CRS "
                    "appropriate for the project region; e.g. "
                    "'EPSG:5635' for European cities)."
                )
        if self.grid_method == "raster_pixels_in_target_crs":
            if self.grid_crs is None:
                raise ValueError(
                    "grid_method='raster_pixels_in_target_crs' requires "
                    "grid_crs to be set explicitly. "
                    "Legacy GHSCI v0 uses an equal-area metric CRS "
                    "(e.g. 'EPSG:5635' for European cities)."
                )
        return self


class RasterGridExpectations(ExpectationSet):
    """At least one cell + one observation, else the run is empty
    (region doesn't intersect raster, or filter is too strict).
    Containment edges are 1-per-cell so checking ``min_relationships``
    is redundant."""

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
    """Vectorize raster pixels intersecting an upstream region into
    ``grid_cell`` features + per-pixel observations. Modern raster-
    native pattern: cells ARE pixels."""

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
        the fetch cache and inject ``source_path`` — so fingerprint, COG check
        and ``derive`` then run exactly as for an uploaded file.

        No-op when ``source_path`` is already set (Mode A / upload). Runs after
        the region upstream resolves and before ``source_fingerprint``,
        mirroring OsmLoader's ``aoi_bbox`` injection. Fetched files are plain
        clipped GeoTIFFs, so COG validation is disabled for them.

        ``force_refresh`` (the per-apply 'refresh sources' intent) drives the
        fetch spec's ``force_refetch`` so a refresh re-downloads the raster
        (the population cache otherwise reuses it across applies).
        """
        if params.get("source_path"):
            return params
        fetch = params.get("fetch")
        if not fetch:
            # Neither source nor fetch: the param validator already rejected
            # this at apply time — defend in depth, let the empty-source path
            # raise its own clear error downstream.
            return params

        from pathlib import Path

        from ghsci.loaders.builtins._population_fetch import (
            PopulationFetchSpec,
            fetch_population_raster,
        )
        from ghsci.loaders.builtins._region_geometry import (
            region_aoi_bbox,
            region_aoi_country_alpha2,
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
        # ``relationship_region_record_ref``.
        bbox = region_aoi_bbox(
            region,
            prefer_buffered=params.get("region_record_ref")
            == "project_region_buffered",
        )
        if bbox is None:
            raise ValueError(
                "RasterGridLoader population fetch could not derive an AOI bbox "
                "from the resolved region."
            )
        spec = PopulationFetchSpec.model_validate(fetch)
        if force_refresh:
            # A 'refresh sources' apply bypasses the population cache too.
            spec = spec.model_copy(update={"force_refetch": True})
        country_alpha2 = params.get("fetch_country_alpha2")
        if country_alpha2 is None and spec.provider == "worldpop":
            country_alpha2 = region_aoi_country_alpha2(region, prefer_buffered=False)
        local_path = fetch_population_raster(
            spec, bbox, country_alpha2, Path(cache_dir)
        )
        return {
            **params,
            "source_path": str(local_path),
            "validate_as_cog": False,
        }

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str:
        """SHA-256 fingerprint of the raster bytes — extends the
        ingestion idempotency key with content identity so that
        re-applies cannot reuse a stale ingestion_run when the
        underlying raster file's bytes changed at the same path.

        **Contract**: external-content loaders MUST return a non-
        ``None`` hash; missing files raise ``FileNotFoundError``
        so the apply fails loud rather than silently rewriting
        canonical rows under the prior run's lineage. Mirrors the
        contract enforced for RasterGridLoader (Codex M6 review #3 +
        M10.6.4 review finding #2).

        Single-file only — multi-tile mosaicking is RasterGridLoader's
        territory; a future RasterGridLoader extension can add
        tile-set fingerprinting if needed.
        """
        import hashlib
        from pathlib import Path as _Path

        from ghsci.loaders._fingerprint import stream_file_into

        source_path = params.get("source_path")
        if not source_path:
            # For a ``fetch`` source, ``resolve_runtime_params`` injects
            # ``source_path`` before this runs; reaching here with no path means
            # the hook didn't run (a wiring bug). Fail loud rather than fall back
            # to a params-only idempotency key.
            raise KeyError(
                "RasterGridLoader.source_fingerprint: no 'source_path' in params "
                "— for a fetch source, resolve_runtime_params must run first to "
                "download + inject the local path; for an upload, source_path is "
                "required. The runner needs a content fingerprint to gate "
                "ingestion-run reuse safely."
            )
        src = _Path(source_path)
        if not src.exists():
            raise FileNotFoundError(
                f"RasterGridLoader.source_fingerprint: source_path {src!s} "
                "does not exist; cannot compute the content fingerprint "
                "that gates safe ingestion-run reuse. Fix the path or "
                "remove the prior succeeded ingestion_run before retrying."
            )
        if not src.is_file():
            raise ValueError(
                f"RasterGridLoader.source_fingerprint: source_path {src!s} "
                "is not a file. Multi-tile rasters are not yet supported "
                "by RasterGridLoader; use a single GeoTIFF (consider "
                "RasterGridLoader's mosaic feature for multi-tile inputs)."
            )
        # Stream-hash (shared helper) to support large rasters without
        # loading the whole file into memory.
        h = hashlib.sha256()
        stream_file_into(h, src)
        return h.hexdigest()

    @classmethod
    def external_file_reports(cls, params: dict[str, Any]) -> list[ExternalFileReport]:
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
        metadata: dict[str, Any] = {}
        fetch = params.get("fetch")
        if fetch is not None:
            spec = PopulationFetchSpec.model_validate(fetch)
            metadata["fetch"] = {"provider": spec.provider, "year": spec.year}
        return [
            ExternalFileReport(
                path=Path(source_path), format="geotiff", metadata_json=metadata
            )
        ]

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = RasterGridLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        if params.validate_as_cog:
            if params.source_path is None:
                raise ValueError(
                    "validate_as_cog=True requires source_path (the fetch "
                    "hook injects it before derive; a missing path here is a "
                    "wiring bug)"
                )
            self._validate_cog(params.source_path)

        region_result: LoaderRunResult = upstreams["region"]
        region_feat = _upstreams.region_feature(
            region_result, params.region_record_ref, loader_name="RasterGridLoader"
        )
        region_polygon_4326 = shapely.wkb.loads(
            bytes.fromhex(region_feat.geometry_wkb_hex)
        )
        region_id: FeatureId = region_feat.id
        relationship_region_record_ref = (
            params.relationship_region_record_ref or params.region_record_ref
        )
        relationship_region_feat = (
            region_feat
            if relationship_region_record_ref == params.region_record_ref
            else _upstreams.region_feature(
                region_result,
                relationship_region_record_ref,
                loader_name="RasterGridLoader",
            )
        )
        relationship_region_polygon_4326 = (
            region_polygon_4326
            if relationship_region_feat.id == region_feat.id
            else shapely.wkb.loads(
                bytes.fromhex(relationship_region_feat.geometry_wkb_hex)
            )
        )
        relationship_region_id: FeatureId = relationship_region_feat.id

        if params.grid_method == "metric_regular":
            cells, observations, relationships = emit_metric_regular_grid(
                ctx,
                params,
                region_polygon_4326,
                feature_type_id,
                region_id,
                relationship_region_polygon_4326=relationship_region_polygon_4326,
                relationship_region_id=relationship_region_id,
            )
        elif params.grid_method == "raster_pixels_in_target_crs":
            cells, observations, relationships = emit_reprojected_pixel_grid(
                ctx,
                params,
                region_polygon_4326,
                feature_type_id,
                region_id,
                relationship_region_polygon_4326=relationship_region_polygon_4326,
                relationship_region_id=relationship_region_id,
            )
        else:
            cells, observations, relationships = iterate_pixels(
                ctx,
                params,
                region_polygon_4326,
                feature_type_id,
                region_id,
                relationship_region_polygon_4326=relationship_region_polygon_4326,
                relationship_region_id=relationship_region_id,
            )
        return CuratedWriteBatch(
            features=cells,
            observations=observations,
            relationships=relationships,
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
                f"{errors!r}. Set validate_as_cog=False to bypass this "
                "check (only safe for casual / dev workflows)."
            )


__all__ = [
    "RasterGridExpectations",
    "RasterGridLoader",
    "RasterGridLoaderParams",
]
