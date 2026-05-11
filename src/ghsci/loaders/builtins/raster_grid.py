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
from uuid import NAMESPACE_DNS, UUID, uuid5

import shapely.geometry  # type: ignore[import-untyped]
import shapely.wkb  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, model_validator
from pyproj import Geod

from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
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

    source_path: str
    """Path to the GeoTIFF (or any rasterio-readable raster). Single
    file only — multi-tile mosaicking is out of scope (deferred
    follow-up: a utility that produces a mosaicked COG)."""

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

        try:
            source_path = params["source_path"]
        except KeyError as exc:
            raise KeyError(
                "RasterGridLoader.source_fingerprint: params missing "
                "'source_path'; the runner requires a content fingerprint "
                "for every external loader to gate ingestion-run reuse "
                "safely."
            ) from exc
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
        # Stream-hash to support large rasters without loading the
        # whole file into memory.
        h = hashlib.sha256()
        with src.open("rb") as f:
            for chunk in iter(lambda: f.read(8192 * 16), b""):
                h.update(chunk)
        return h.hexdigest()

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = RasterGridLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        if params.validate_as_cog:
            self._validate_cog(params.source_path)

        region_result: LoaderRunResult = upstreams["region"]
        region_feature = self._pick_region(region_result, params.region_record_ref)
        region_polygon_4326 = shapely.wkb.loads(
            bytes.fromhex(region_feature.geometry_wkb_hex)
        )
        region_id: FeatureId = region_feature.id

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
    def _pick_region(region_result: LoaderRunResult, record_ref: str) -> Any:
        feats = region_result.applied.get("features", [])
        for feat in feats:
            if feat.source_record_ref == record_ref:
                return feat
        raise ValueError(
            f"RasterGridLoader: region feature {record_ref!r} not found in "
            f"upstream 'region' loader's results "
            f"(saw {[f.source_record_ref for f in feats]!r}). "
            "Set RasterGridLoaderParams.region_record_ref to match the "
            "upstream region's source_record_ref."
        )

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
        from rasterio.windows import from_bounds

        cells: list[FeatureWrite] = []
        observations: list[ObservationWrite] = []
        relationships: list[RelationshipWrite] = []

        with rasterio.open(params.source_path) as src:
            if not 1 <= params.band <= src.count:
                raise ValueError(
                    f"RasterGridLoader: band={params.band} is out of range "
                    f"for {params.source_path!r} (band_count={src.count})."
                )
            nodata = params.nodata if params.nodata is not None else src.nodata
            raster_crs = src.crs

            # Region geometry in raster CRS (one reprojection).
            to_raster = pyproj.Transformer.from_crs(
                "EPSG:4326", raster_crs, always_xy=True
            ).transform
            to_4326 = pyproj.Transformer.from_crs(
                raster_crs, "EPSG:4326", always_xy=True
            ).transform
            region_in_raster = sops.transform(to_raster, region_polygon_4326)

            # Read only the window covering the region (avoid full
            # raster reads on continent-scale tiles).
            try:
                window = from_bounds(*region_in_raster.bounds, transform=src.transform)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(
                    f"RasterGridLoader: region bounds {region_in_raster.bounds} "
                    f"don't intersect raster {params.source_path!r}."
                ) from exc
            window = window.round_offsets().round_lengths()
            band_data = src.read(params.band, window=window, masked=False)
            window_transform = src.window_transform(window)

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
                    # Geodesic area on WGS84 — same method
                    # population_per_sqkm uses; precomputed here so
                    # the kernel reads from attributes_json.
                    area_km2 = (
                        abs(float(_GEOD.geometry_area_perimeter(pixel_4326)[0]))
                        / 1_000_000.0
                    )
                    # Raster-global pixel coordinates (NOT window-
                    # local). Stable across runs irrespective of
                    # which sub-window the loader chose to read.
                    row_global = row_off + r
                    col_global = col_off + c
                    record_ref = f"px_{row_global}_{col_global}"
                    cell_id = FeatureId(
                        uuid5(
                            NAMESPACE_DNS,
                            f"ghsci.feature|{feature_type_id}|"
                            f"{ctx.source_id}|{record_ref}",
                        )
                    )
                    cells.append(
                        FeatureWrite(
                            id=cell_id,
                            feature_type_id=feature_type_id,
                            type_slug="grid_cell",
                            source_id=ctx.source_id,
                            ingestion_run_id=ctx.ingestion_run_id,
                            geometry_wkb_hex=shapely.wkb.dumps(pixel_4326)
                            .hex()
                            .upper(),
                            source_record_ref=record_ref,
                            attributes_json={
                                "row": row_global,
                                "col": col_global,
                                "area_intersection_pct": area_pct,
                                "area_km2": area_km2,
                            },
                            valid_from=ctx.started_at,
                        )
                    )
                    observations.append(
                        ObservationWrite(
                            feature_id=cell_id,
                            source_id=ctx.source_id,
                            ingestion_run_id=ctx.ingestion_run_id,
                            attribute_key=params.attribute_key,
                            value_type="numeric",
                            value_numeric=obs_value,
                            unit=params.unit,
                            valid_from=ctx.started_at,
                            lineage_json={
                                "source_raster_path": params.source_path,
                                "band": params.band,
                                "row": row_global,
                                "col": col_global,
                                "raster_crs": str(raster_crs),
                            },
                        )
                    )
                    relationships.append(
                        RelationshipWrite(
                            parent_feature_id=region_id,
                            child_feature_id=cell_id,
                            relationship_kind="spatial_containment",
                            derived_from_ingestion_run_id=ctx.ingestion_run_id,
                            valid_from=ctx.started_at,
                        )
                    )

        return cells, observations, relationships


__all__ = [
    "RasterGridExpectations",
    "RasterGridLoader",
    "RasterGridLoaderParams",
]
