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

import shapely.geometry
import shapely.wkb
from pydantic import BaseModel, ConfigDict, model_validator
from pyproj import Geod

from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._population_fetch import PopulationFetchSpec
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    ExternalFileReport,
    LoaderContext,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite

_GEOD = Geod(ellps="WGS84")
# Reused at emit time to stash ``area_km2`` per pixel cell on
# ``FeatureWrite.attributes_json``. Per Slice 5 of the profiling plan
# (population_per_sqkm), precomputing area at insert time turns the
# downstream kernel's per-row pyproj call into a dict lookup.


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
        # Population uses the unbuffered analysis region (matching the region
        # the grid is vectorized against), not the buffered acquisition region.
        bbox = region_aoi_bbox(region, prefer_buffered=False)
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

        if params.grid_method == "metric_regular":
            cells, observations, relationships = self._emit_metric_regular_grid(
                ctx, params, region_polygon_4326, feature_type_id, region_id
            )
        elif params.grid_method == "raster_pixels_in_target_crs":
            cells, observations, relationships = self._emit_reprojected_pixel_grid(
                ctx, params, region_polygon_4326, feature_type_id, region_id
            )
        else:
            cells, observations, relationships = self._iterate_pixels(
                ctx, params, region_polygon_4326, feature_type_id, region_id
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

    @staticmethod
    def _open_region_window(
        src: Any, params: RasterGridLoaderParams, region_polygon_4326: Any
    ) -> tuple[Any, Any, Any, float | None, Any]:
        """Shared raster-read prologue for all three ``grid_method``
        modes: validate the band, resolve nodata (param override beats
        raster metadata), project the region into the raster's CRS, and
        read ONLY the window covering the region (avoid full raster
        reads on continent-scale tiles).

        Returns ``(band_data, window, window_transform, nodata,
        region_in_src)`` where ``region_in_src`` is the region polygon
        in the source raster's CRS.
        """
        import pyproj
        import shapely.ops as sops
        from rasterio.windows import from_bounds

        if not 1 <= params.band <= src.count:
            raise ValueError(
                f"RasterGridLoader: band={params.band} is out of range "
                f"for {params.source_path!r} (band_count={src.count})."
            )
        nodata = params.nodata if params.nodata is not None else src.nodata

        to_src = pyproj.Transformer.from_crs(
            "EPSG:4326", src.crs, always_xy=True
        ).transform
        region_in_src = sops.transform(to_src, region_polygon_4326)
        try:
            window = from_bounds(*region_in_src.bounds, transform=src.transform)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(
                f"RasterGridLoader: region bounds {region_in_src.bounds} "
                f"don't intersect raster {params.source_path!r}."
            ) from exc
        window = window.round_offsets().round_lengths()
        band_data = src.read(params.band, window=window, masked=False)
        return band_data, window, src.window_transform(window), nodata, region_in_src

    def _emit_cell(
        self,
        ctx: LoaderContext,
        params: RasterGridLoaderParams,
        *,
        feature_type_id: FeatureTypeId,
        region_id: FeatureId,
        record_ref: str,
        cell_geom_4326: Any,
        value: float,
        row: int,
        col: int,
        area_intersection_pct: float,
        extra_attrs: dict[str, Any],
        lineage_extra: dict[str, Any],
    ) -> tuple[FeatureWrite, ObservationWrite, RelationshipWrite]:
        """Build the per-cell ``FeatureWrite`` + ``ObservationWrite`` +
        ``spatial_containment`` ``RelationshipWrite`` triple shared by
        all three ``grid_method`` modes.

        The feature id is the deterministic UUID5 of ``record_ref``
        (raster-global ``px_*`` / fishnet-stable ``mr_*`` /
        reprojection-grid ``rt_*`` — see each mode's record_ref
        derivation; do NOT change the formats, scenario replay depends
        on them). ``area_km2`` is the geodesic WGS84 area precomputed
        for downstream density kernels; ``area_intersection_pct`` is
        the cell∩region area fraction computed in the mode's working
        CRS (the params contract: every emitted cell carries it).
        ``extra_attrs`` / ``lineage_extra`` carry the mode-specific
        attribute and lineage tail keys.
        """
        cell_id = feature_id_for(feature_type_id, ctx.source_id, record_ref)
        area_km2 = (
            abs(float(_GEOD.geometry_area_perimeter(cell_geom_4326)[0])) / 1_000_000.0
        )
        feature = FeatureWrite(
            id=cell_id,
            feature_type_id=feature_type_id,
            type_slug="grid_cell",
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            geometry_wkb_hex=shapely.wkb.dumps(cell_geom_4326).hex().upper(),
            source_record_ref=record_ref,
            attributes_json={
                "row": row,
                "col": col,
                "area_intersection_pct": area_intersection_pct,
                "area_km2": area_km2,
                **extra_attrs,
            },
            valid_from=ctx.started_at,
        )
        observation = ObservationWrite(
            feature_id=cell_id,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            attribute_key=params.attribute_key,
            value_type="numeric",
            value_numeric=value,
            unit=params.unit,
            valid_from=ctx.started_at,
            lineage_json={
                "source_raster_path": params.source_path,
                "band": params.band,
                **lineage_extra,
            },
        )
        relationship = RelationshipWrite(
            parent_feature_id=region_id,
            child_feature_id=cell_id,
            relationship_kind="spatial_containment",
            derived_from_ingestion_run_id=ctx.ingestion_run_id,
            valid_from=ctx.started_at,
        )
        return feature, observation, relationship

    def _emit_metric_regular_grid(
        self,
        ctx: LoaderContext,
        params: RasterGridLoaderParams,
        region_polygon_4326: Any,
        feature_type_id: FeatureTypeId,
        region_id: FeatureId,
    ) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
        """Legacy-parity grid construction (metric_regular method).

        Build a regular ``grid_size_m × grid_size_m`` fishnet over the
        urban polygon in ``params.grid_crs``; for each cell, compute
        an **area-weighted** sum of raster pixels that intersect it;
        emit one ``grid_cell`` per fishnet cell + one observation
        carrying the area-weighted ``attribute_key`` value.

        Mirrors legacy GHSCI v0:

        1. ``_01_create_study_region.py`` builds the 100 m metric
           grid via ``ST_Buffer`` + grid generation in PostGIS.
        2. ``_05_compile_grid.py`` calls
           ``zonal_stats(grid_cells, raster, stats='sum')`` (which
           handles the area-weighting automatically via rasterstats'
           ``all_touched=False`` default).

        v2 replicates this without rasterstats by:

        - Building the fishnet as shapely boxes in ``params.grid_crs``
        - Reading the raster once over the bounded window
        - For each cell, intersecting with all overlapping pixel
          polygons in the raster's CRS; pop contribution =
          ``pixel_value × (intersection_area / pixel_area)``
        - Summing contributions per cell

        Architectural trade-off vs ``raster_pixels``: this method
        emits cells aligned to a stable metric grid rather than to
        the raster's native (Mollweide-distorted) pixel layout. The
        result is a tighter ``corr(cell_pop, cell_density)`` for
        downstream Family-2 density indicators (see parity report
        2026-05-12 §3 / §6 for the trade-off rationale).
        """
        import math

        import pyproj
        import rasterio
        import shapely.ops as sops

        cells: list[FeatureWrite] = []
        observations: list[ObservationWrite] = []
        relationships: list[RelationshipWrite] = []

        # ---- Step 1: build the fishnet in params.grid_crs --------
        to_metric = pyproj.Transformer.from_crs(
            "EPSG:4326", params.grid_crs, always_xy=True
        ).transform
        to_4326 = pyproj.Transformer.from_crs(
            params.grid_crs, "EPSG:4326", always_xy=True
        ).transform
        region_metric = sops.transform(to_metric, region_polygon_4326)
        min_x, min_y, max_x, max_y = region_metric.bounds
        if params.grid_size_m is None:
            raise ValueError("grid_size_m is required for the metric fishnet grid mode")
        gsize = float(params.grid_size_m)
        # Snap origin to multiples of gsize so re-applies produce
        # deterministic cell ids (legacy uses ST_SnapToGrid).
        min_x = math.floor(min_x / gsize) * gsize
        min_y = math.floor(min_y / gsize) * gsize
        n_cols = int(math.ceil((max_x - min_x) / gsize))
        n_rows = int(math.ceil((max_y - min_y) / gsize))

        # Pre-build candidate cells whose bbox intersects the region.
        candidate_cells: list[tuple[int, int, Any]] = []  # (col, row, cell_metric)
        for row in range(n_rows):
            for col in range(n_cols):
                cx0 = min_x + col * gsize
                cx1 = cx0 + gsize
                cy0 = min_y + row * gsize
                cy1 = cy0 + gsize
                cell_metric = shapely.geometry.box(cx0, cy0, cx1, cy1)
                # Cheap pre-filter: bbox overlap; precise intersect
                # check below before emission.
                if cell_metric.intersects(region_metric):
                    candidate_cells.append((col, row, cell_metric))

        if not candidate_cells:
            return cells, observations, relationships

        # ---- Step 2: read raster + build pixel-area index -------
        with rasterio.open(params.source_path) as src:
            band_data, _window, window_transform, nodata, region_in_raster = (
                self._open_region_window(src, params, region_polygon_4326)
            )
            metric_to_raster = pyproj.Transformer.from_crs(
                params.grid_crs, src.crs, always_xy=True
            ).transform
            px_size_x = abs(window_transform.a)
            px_size_y = abs(window_transform.e)
            origin_x = window_transform.c
            origin_y = window_transform.f
            pixel_area = px_size_x * px_size_y

            # Per-cell area-weighted accumulation.
            from shapely.strtree import STRtree

            # Build pixel-polygon list once (in raster CRS) for STRtree.
            pixel_polys: list[Any] = []
            pixel_values: list[float] = []
            for r in range(band_data.shape[0]):
                for c in range(band_data.shape[1]):
                    raw = float(band_data[r, c])
                    if math.isnan(raw):
                        continue
                    if nodata is not None and raw == float(nodata):
                        continue
                    if params.round_value:
                        raw = round(raw)
                    if (
                        params.min_value_threshold is not None
                        and raw < params.min_value_threshold
                    ):
                        continue
                    minx = origin_x + c * px_size_x
                    maxx = minx + px_size_x
                    maxy = origin_y - r * px_size_y
                    miny = maxy - px_size_y
                    pixel_polys.append(shapely.geometry.box(minx, miny, maxx, maxy))
                    pixel_values.append(raw)

            if not pixel_polys:
                return cells, observations, relationships

            pixel_tree = STRtree(pixel_polys)

            # ---- Step 3: per-cell area-weighted sum + emit -----
            for col, row, cell_metric in candidate_cells:
                # Project the cell into raster CRS for intersection
                # with raster pixels.
                cell_raster = sops.transform(metric_to_raster, cell_metric)
                if not region_in_raster.intersects(cell_raster):
                    continue
                # Clip cell to region (we don't want to count area
                # outside the urban polygon).
                cell_clipped_raster = cell_raster.intersection(region_in_raster)
                if cell_clipped_raster.is_empty:
                    continue
                candidate_idxs = pixel_tree.query(
                    cell_clipped_raster, predicate="intersects"
                )
                if len(candidate_idxs) == 0:
                    continue
                pop_sum = 0.0
                for ci in candidate_idxs:
                    pix = pixel_polys[int(ci)]
                    inter = pix.intersection(cell_clipped_raster)
                    if inter.is_empty or pixel_area == 0:
                        continue
                    pop_sum += pixel_values[int(ci)] * (inter.area / pixel_area)
                if (
                    params.min_value_threshold is not None
                    and pop_sum < params.min_value_threshold
                ):
                    continue

                # Cell∩region fraction in the fishnet's working CRS
                # (params contract: every emitted cell carries it).
                inter_metric = cell_metric.intersection(region_metric)
                area_pct = (
                    inter_metric.area / cell_metric.area
                    if cell_metric.area > 0
                    else 0.0
                )
                # Build the storage-shape cell (geometry in EPSG:4326).
                cell_4326 = sops.transform(to_4326, cell_metric)
                # ``row``/``col`` are fishnet grid indices in the snapped
                # metric grid (stable for a given region+grid_size). They must
                # NOT be offset by the raster window's pixel offsets (a
                # different coordinate space) — doing so made the ref shift when
                # the source raster changed, breaking deterministic replay. The
                # pixel-grid path (below) is the one that is legitimately
                # raster-global.
                feature, observation, relationship = self._emit_cell(
                    ctx,
                    params,
                    feature_type_id=feature_type_id,
                    region_id=region_id,
                    record_ref=f"mr_{row}_{col}",
                    cell_geom_4326=cell_4326,
                    value=pop_sum,
                    row=row,
                    col=col,
                    area_intersection_pct=area_pct,
                    extra_attrs={
                        "grid_method": "metric_regular",
                        "grid_size_m": gsize,
                    },
                    lineage_extra={
                        "grid_method": "metric_regular",
                        "grid_size_m": gsize,
                        "grid_crs": params.grid_crs,
                    },
                )
                cells.append(feature)
                observations.append(observation)
                relationships.append(relationship)
        return cells, observations, relationships

    def _emit_reprojected_pixel_grid(
        self,
        ctx: LoaderContext,
        params: RasterGridLoaderParams,
        region_polygon_4326: Any,
        feature_type_id: FeatureTypeId,
        region_id: FeatureId,
    ) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
        """True legacy GHSCI v0 grid construction (raster_pixels_in_target_crs).

        Reproject the raster to ``params.grid_crs`` via
        ``rasterio.warp.reproject`` (nearest-neighbor) BEFORE
        vectorizing pixels. The reprojected pixels become grid_cells.
        Mirrors legacy ``_04_create_population_grid.py``:

        - ``gdal.Translate(projWin=bbox)`` clips to buffered region bbox
        - ``reproject_raster`` to project metric CRS
        - ``raster2pgsql -t 1x1`` vectorizes one PostGIS cell per pixel
        - ``ST_ConvexHull(rast)`` stamps the pixel polygon

        Differs from ``raster_pixels`` (which vectorises in the
        raster's native CRS then reprojects geometry to EPSG:4326)
        and from ``metric_regular`` (which builds a synthetic
        fishnet). This is the closest possible match to legacy's
        grid origin and tessellation, because the cell positions are
        determined by ``rasterio``'s reprojection grid — same
        primitive ``gdal warp`` legacy uses.
        """
        import math

        import numpy as np
        import pyproj
        import rasterio
        import shapely.ops as sops
        from rasterio.warp import (
            Resampling,
            calculate_default_transform,
            reproject,
        )
        from rasterio.windows import bounds as window_bounds

        cells: list[FeatureWrite] = []
        observations: list[ObservationWrite] = []
        relationships: list[RelationshipWrite] = []

        target_crs = params.grid_crs
        with rasterio.open(params.source_path) as src:
            band_data, window, src_window_transform, nodata, _region_in_src = (
                self._open_region_window(src, params, region_polygon_4326)
            )
            src_data = band_data.astype(np.float64)
            if src_data.size == 0:
                return cells, observations, relationships
            win_left, win_bottom, win_right, win_top = window_bounds(
                window, src.transform
            )

            # Destination grid in target_crs. ``calculate_default_transform``
            # derives the destination dimensions + transform correctly across
            # CRS units (the old code reused the source-CRS pixel size as the
            # target-CRS resolution, which exploded the array to millions of
            # columns when the source was geographic and the target metric).
            dst_transform, n_cols_t, n_rows_t = calculate_default_transform(
                src.crs,
                target_crs,
                src_data.shape[1],
                src_data.shape[0],
                left=win_left,
                bottom=win_bottom,
                right=win_right,
                top=win_top,
            )
            to_target = pyproj.Transformer.from_crs(
                "EPSG:4326", target_crs, always_xy=True
            ).transform
            region_target = sops.transform(to_target, region_polygon_4326)

            dst_array = np.full(
                (n_rows_t, n_cols_t),
                fill_value=(nodata if nodata is not None else np.nan),
                dtype=np.float64,
            )
            resampling_alg = getattr(Resampling, params.resampling_method)
            reproject(
                source=src_data,
                destination=dst_array,
                src_transform=src_window_transform,
                src_crs=src.crs,
                dst_transform=dst_transform,
                dst_crs=target_crs,
                resampling=resampling_alg,
                src_nodata=nodata,
                dst_nodata=nodata,
            )

            to_4326 = pyproj.Transformer.from_crs(
                target_crs, "EPSG:4326", always_xy=True
            ).transform

            px_size_x = abs(dst_transform.a)
            px_size_y = abs(dst_transform.e)
            origin_x = dst_transform.c
            origin_y = dst_transform.f
            for r in range(dst_array.shape[0]):
                for c in range(dst_array.shape[1]):
                    raw = float(dst_array[r, c])
                    if math.isnan(raw):
                        continue
                    if nodata is not None and raw == float(nodata):
                        continue
                    if params.round_value:
                        raw = round(raw)
                    if (
                        params.min_value_threshold is not None
                        and raw < params.min_value_threshold
                    ):
                        continue
                    minx = origin_x + c * px_size_x
                    maxx = minx + px_size_x
                    maxy = origin_y - r * px_size_y
                    miny = maxy - px_size_y
                    pixel_target = shapely.geometry.box(minx, miny, maxx, maxy)
                    # Region clip in the target CRS. ``area_pct`` is the
                    # pixel∩region fraction in the mode's working CRS
                    # (params contract: every emitted cell carries it).
                    if params.pixel_inclusion == "centroid":
                        if not region_target.contains(pixel_target.centroid):
                            continue
                        area_pct = 1.0
                    else:
                        inter = pixel_target.intersection(region_target)
                        if inter.is_empty:
                            continue
                        area_pct = (
                            inter.area / pixel_target.area
                            if pixel_target.area > 0
                            else 0.0
                        )
                    # Build storage-shape geometry in EPSG:4326.
                    pixel_4326 = sops.transform(to_4326, pixel_target)
                    feature, observation, relationship = self._emit_cell(
                        ctx,
                        params,
                        feature_type_id=feature_type_id,
                        region_id=region_id,
                        record_ref=f"rt_{r}_{c}",
                        cell_geom_4326=pixel_4326,
                        value=raw,
                        row=r,
                        col=c,
                        area_intersection_pct=area_pct,
                        extra_attrs={
                            "grid_method": "raster_pixels_in_target_crs",
                            "grid_crs": target_crs,
                        },
                        lineage_extra={
                            "grid_method": "raster_pixels_in_target_crs",
                            "grid_crs": target_crs,
                        },
                    )
                    cells.append(feature)
                    observations.append(observation)
                    relationships.append(relationship)
        return cells, observations, relationships

    def _iterate_pixels(
        self,
        ctx: LoaderContext,
        params: RasterGridLoaderParams,
        region_polygon_4326: Any,
        feature_type_id: FeatureTypeId,
        region_id: FeatureId,
    ) -> tuple[list[FeatureWrite], list[ObservationWrite], list[RelationshipWrite]]:
        """The single raster-read pass. Reproject region into raster
        CRS once, walk the raster's window, emit pixels in-region.
        """
        import math

        import pyproj
        import rasterio
        import shapely.ops as sops

        cells: list[FeatureWrite] = []
        observations: list[ObservationWrite] = []
        relationships: list[RelationshipWrite] = []

        with rasterio.open(params.source_path) as src:
            raster_crs = src.crs
            band_data, window, window_transform, nodata, region_in_raster = (
                self._open_region_window(src, params, region_polygon_4326)
            )
            to_4326 = pyproj.Transformer.from_crs(
                raster_crs, "EPSG:4326", always_xy=True
            ).transform

            px_size_x = abs(window_transform.a)
            px_size_y = abs(window_transform.e)
            origin_x = window_transform.c
            origin_y = window_transform.f
            # row/col offsets so we can convert window-local indices
            # back to raster-global coordinates. Required for stable
            # deterministic feature IDs across runs with different
            # region windows over the same raster — without this, the
            # same physical pixel gets a new UUID5 every time the
            # region polygon shifts. Codex M10.6.4 finding #3.
            row_off = int(window.row_off)
            col_off = int(window.col_off)

            for r in range(band_data.shape[0]):
                for c in range(band_data.shape[1]):
                    raw = float(band_data[r, c])
                    if math.isnan(raw):
                        continue
                    if nodata is not None and raw == float(nodata):
                        continue
                    # Pixel polygon in raster CRS.
                    minx = origin_x + c * px_size_x
                    maxx = minx + px_size_x
                    maxy = origin_y - r * px_size_y
                    miny = maxy - px_size_y
                    pixel_raster = shapely.geometry.box(minx, miny, maxx, maxy)

                    # Boundary policy.
                    if params.pixel_inclusion == "centroid":
                        if not region_in_raster.contains(pixel_raster.centroid):
                            continue
                        area_pct = 1.0
                    else:
                        inter = pixel_raster.intersection(region_in_raster)
                        if inter.is_empty:
                            continue
                        if pixel_raster.area > 0:
                            area_pct = inter.area / pixel_raster.area
                        else:
                            area_pct = 0.0
                        if (
                            params.min_intersection_pct is not None
                            and area_pct < params.min_intersection_pct
                        ):
                            continue

                    # Optional rounding (legacy GHS-POP convention).
                    obs_value = round(raw) if params.round_value else raw
                    # Optional below-threshold filter (legacy
                    # ``pop_min_threshold``). Applies to the
                    # post-rounding value if rounding is on.
                    if (
                        params.min_value_threshold is not None
                        and obs_value < params.min_value_threshold
                    ):
                        continue

                    pixel_4326 = sops.transform(to_4326, pixel_raster)
                    # Raster-global pixel coordinates (NOT window-
                    # local). Stable across runs irrespective of
                    # which sub-window the loader chose to read.
                    row_global = row_off + r
                    col_global = col_off + c
                    feature, observation, relationship = self._emit_cell(
                        ctx,
                        params,
                        feature_type_id=feature_type_id,
                        region_id=region_id,
                        record_ref=f"px_{row_global}_{col_global}",
                        cell_geom_4326=pixel_4326,
                        value=obs_value,
                        row=row_global,
                        col=col_global,
                        area_intersection_pct=area_pct,
                        extra_attrs={},
                        lineage_extra={
                            "row": row_global,
                            "col": col_global,
                            "raster_crs": str(raster_crs),
                        },
                    )
                    cells.append(feature)
                    observations.append(observation)
                    relationships.append(relationship)

        return cells, observations, relationships


__all__ = [
    "RasterGridExpectations",
    "RasterGridLoader",
    "RasterGridLoaderParams",
]
