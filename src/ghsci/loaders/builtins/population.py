"""``GhsPopLoader`` — multi-step external loader for population data.

Per ``docs/architecture/19_POPULATION_VERTICAL_SLICE.md`` "Inputs"
and ``05_DATA_PIPELINE.md`` "Multi-step external loader (GhsPopLoader)":
the loader fetches population data, standardizes it, and writes
per-grid_cell observations.

**Supported input formats** (auto-detected by extension; override with
``format`` param):
- ``csv`` (M5 path; columns ``cell_record_ref,population``) — kept for
  test fixtures that don't carry a raster toolchain.
- ``raster`` (M7 path; GeoTIFF GHS-POP product) — standardize emits a
  validated COG via rio-cogeo; ``to_curated`` runs exactextract zonal
  stats per grid cell. CRS handling: the raster keeps its source CRS
  (typically ESRI:54009 Mollweide for GHS-POP); cells are reprojected
  to the raster CRS at the zonal-stats step per
  ``19_POPULATION_VERTICAL_SLICE.md`` claim 11 ("reprojection happens
  at exactly one step").

The loader produces ``observation`` rows on grid_cell features with
``attribute_key="population_total"`` and ``unit="people"`` per the
architecture's recommended observation key naming.
"""

from __future__ import annotations

import csv
import hashlib
import shutil
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    RawAsset,
    StandardizedAsset,
)
from ghsci.storage.ids import (
    DataSourceId,
    IngestionRunId,
)
from ghsci.storage.interfaces.observation import ObservationWrite


class GhsPopLoaderParams(BaseModel):
    """Validated input for ``GhsPopLoader``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_path: str
    """Local file path to the source file (CSV or GeoTIFF). v1
    supports local files only; HTTP fetch via httpx + ETag/Last-
    Modified caching is a follow-up. The runner verifies the file
    exists at fetch time."""

    format: str | None = None
    """``"csv"`` or ``"raster"``. ``None`` (default) auto-detects
    from the file extension: ``.csv`` → csv, ``.tif``/``.tiff`` →
    raster. Explicit override wins. Validated against a closed
    enum below."""

    attribute_key: str = "population_total"
    """Observation ``attribute_key`` produced for each grid_cell.
    Recommended key per
    ``19_POPULATION_VERTICAL_SLICE.md`` "Curated observations"."""

    unit: str = "people"

    raster_band: int = 1
    """1-indexed band carrying the population count. GHS-POP is
    single-band; this knob exists for products that pack
    sub-population strata into multiple bands."""

    raster_nodata: float | None = None
    """Override the raster's embedded NoData value. Most products
    embed it correctly; the operator-supplied override is for the
    rare case where the file is malformed (e.g. legacy GHS-POP
    R2019 tiles with missing nodata metadata). exactextract
    natively skips nodata pixels."""

    @model_validator(mode="after")
    def _supported_format(self) -> GhsPopLoaderParams:
        if self.format is not None and self.format not in ("csv", "raster"):
            raise ValueError(
                f"GhsPopLoader: unsupported format={self.format!r}; "
                "expected 'csv' or 'raster' (or None to auto-detect)."
            )
        return self

    def resolved_format(self) -> str:
        """Auto-detect from extension if ``format`` is None."""
        if self.format is not None:
            return self.format
        suffix = Path(self.source_path).suffix.lower()
        if suffix == ".csv":
            return "csv"
        if suffix in (".tif", ".tiff"):
            return "raster"
        raise ValueError(
            f"GhsPopLoader: cannot auto-detect format from "
            f"{self.source_path!r} (extension={suffix!r}). Set "
            "params.format explicitly to 'csv' or 'raster'."
        )


class GhsPopExpectations(ExpectationSet):
    """Validation suite. Reject runs that produce zero observations
    (empty CSV, all rows referencing unknown cell_record_refs).
    Real-raster expectations (CRS match, NoData policy, value-range
    bounds) are a follow-up alongside the raster path."""

    expected_min_observations: int = 1


@source_loader(
    provider="GHS-POP",
    integration_role="population",
    upstream_loaders=["grid_cells"],
    transformation_steps=["raw_fetch", "standardize_to_cog", "to_curated"],
    standardized_contract="raster_v1",
    produces_observation_keys=["population_total"],
    parameters=GhsPopLoaderParams,
    expectation_set=GhsPopExpectations,
)
class GhsPopLoader:
    """Population loader.

    v1 reads a CSV (cell_record_ref, population). The
    ``standardized_contract='raster_v1'`` declaration anticipates the
    raster path; the v1 standardize step copies the CSV into the
    Standardized zone unchanged (a placeholder for the COG-conversion
    step), and ``to_curated`` reads it to build observation rows.
    """

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str:
        """Return a SHA-256 fingerprint of the loader's external
        input so the runner can extend the ingestion idempotency
        key with content identity (Codex M6 review #3).

        Without this, two applies that POST the same
        ``source_path`` but where the underlying file's BYTES have
        changed between calls would collide on the same key, reuse
        the prior succeeded ingestion_run, and silently mutate
        canonical rows under stale lineage.

        **Contract**: external-content loaders MUST return a non-
        ``None`` hash. Returning ``None`` would let the idempotency
        key fall back to params-only and silently reuse a stale
        succeeded ingestion_run when the source file is now missing
        (Codex M6 review #5). On unreadable input we raise
        ``FileNotFoundError`` so the apply fails loud at the
        runner's pre-ingest validation rather than silently
        rewriting canonical rows under the prior run's lineage."""
        from pathlib import Path as _Path

        try:
            source_path = params["source_path"]
        except KeyError as exc:
            raise KeyError(
                "GhsPopLoader.source_fingerprint: params missing 'source_path'; "
                "the runner requires a content fingerprint for every external "
                "loader to gate ingestion-run reuse safely."
            ) from exc
        src = _Path(source_path)
        if not src.exists():
            raise FileNotFoundError(
                f"GhsPopLoader.source_fingerprint: source_path {src!s} does "
                "not exist; cannot compute the content fingerprint that gates "
                "safe ingestion-run reuse. Fix the path or remove the prior "
                "succeeded ingestion_run before retrying."
            )
        return hashlib.sha256(src.read_bytes()).hexdigest()

    def fetch_raw(self, ctx: LoaderContext) -> RawAsset:
        params = GhsPopLoaderParams.model_validate(ctx.params)
        src = Path(params.source_path)
        if not src.exists():
            raise FileNotFoundError(f"GhsPopLoader: source_path {src!s} does not exist")

        sha256 = hashlib.sha256(src.read_bytes()).hexdigest()
        # Per 05_DATA_PIPELINE.md "Raw" — content-addressed path
        # under raw_dir, keyed by the sha256 prefix so identical
        # content lands in the same place on re-fetch.
        landing = ctx.raw_dir / sha256[:8] / src.name
        landing.parent.mkdir(parents=True, exist_ok=True)
        if not landing.exists():
            shutil.copyfile(src, landing)
        return RawAsset(
            path=landing,
            content_sha256=sha256,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            original_name=src.name,
            metadata_json={
                "format": params.resolved_format(),
                "fetched_from": str(src),
            },
        )

    def standardize(self, ctx: LoaderContext, raw: RawAsset) -> StandardizedAsset:
        params = GhsPopLoaderParams.model_validate(ctx.params)
        fmt = params.resolved_format()
        if fmt == "csv":
            return self._standardize_csv(ctx, raw)
        return self._standardize_raster(ctx, raw, params)

    def _standardize_csv(self, ctx: LoaderContext, raw: RawAsset) -> StandardizedAsset:
        """CSV passthrough. Pre-M7 path; kept for tests that don't
        carry the raster toolchain."""
        standardized_path = ctx.standardized_dir / raw.path.name
        standardized_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(raw.path, standardized_path)
        return StandardizedAsset(
            path=standardized_path,
            contract="raster_v1",  # nominal; csv carries no spatial CRS
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            metadata_json={
                "format": "csv",
                "raw_sha256": raw.content_sha256,
            },
        )

    def _standardize_raster(
        self,
        ctx: LoaderContext,
        raw: RawAsset,
        params: GhsPopLoaderParams,
    ) -> StandardizedAsset:
        """COG-ify the input GeoTIFF via rio-cogeo. Records CRS,
        nodata, band/dimension metadata. The raster keeps its source
        CRS — reprojection happens once, at ``to_curated`` (per
        ``19_POPULATION_VERTICAL_SLICE.md`` claim 11)."""
        import rasterio
        from rio_cogeo.cogeo import cog_translate
        from rio_cogeo.profiles import cog_profiles

        standardized_path = (
            ctx.standardized_dir / f"{raw.path.stem}.cog{raw.path.suffix}"
        )
        standardized_path.parent.mkdir(parents=True, exist_ok=True)

        # rio-cogeo deflate profile = lossless, broad reader support.
        # The COG output enables HTTP range reads + windowed access
        # (``05_DATA_PIPELINE.md`` "Large-raster reading pattern"),
        # which downstream zonal stats can exploit when the asset is
        # remote.
        cog_translate(
            str(raw.path),
            str(standardized_path),
            cog_profiles.get("deflate"),
            in_memory=False,
            quiet=True,
        )

        with rasterio.open(standardized_path) as ds:
            crs = ds.crs.to_string() if ds.crs else None
            nodata = (
                params.raster_nodata if params.raster_nodata is not None else ds.nodata
            )
            metadata = {
                "format": "raster",
                "raw_sha256": raw.content_sha256,
                "crs": crs,
                "nodata": float(nodata) if nodata is not None else None,
                "band_count": ds.count,
                "width": ds.width,
                "height": ds.height,
                "dtype": str(ds.dtypes[0]),
            }
        return StandardizedAsset(
            path=standardized_path,
            contract="raster_v1",
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            metadata_json=metadata,
        )

    def to_curated(
        self,
        ctx: LoaderContext,
        std: StandardizedAsset,
        upstreams: dict[str, LoaderRunResult],
    ) -> CuratedWriteBatch:
        params = GhsPopLoaderParams.model_validate(ctx.params)
        grid_result = upstreams.get("grid_cells")
        if grid_result is None:
            raise ValueError("GhsPopLoader.to_curated: 'grid_cells' upstream missing")

        if params.resolved_format() == "csv":
            return self._curated_from_csv(ctx, std, grid_result, params)
        return self._curated_from_raster(ctx, std, grid_result, params)

    def _curated_from_csv(
        self,
        ctx: LoaderContext,
        std: StandardizedAsset,
        grid_result: LoaderRunResult,
        params: GhsPopLoaderParams,
    ) -> CuratedWriteBatch:
        cells_by_ref = {f.source_record_ref: f for f in grid_result.applied["features"]}

        observations: list[ObservationWrite] = []
        with std.path.open(newline="") as fp:
            reader = csv.DictReader(fp)
            for row in reader:
                cell_ref = row.get("cell_record_ref", "").strip()
                value_text = row.get("population", "").strip()
                if not cell_ref or not value_text:
                    continue
                cell = cells_by_ref.get(cell_ref)
                if cell is None:
                    # Architecture quarantines unmatched records; the
                    # quarantine evaluator wiring is a follow-up
                    # slice. Skip silently for now.
                    continue
                observations.append(
                    ObservationWrite(
                        feature_id=cell.id,
                        source_id=ctx.source_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        attribute_key=params.attribute_key,
                        value_type="numeric",
                        value_numeric=float(value_text),
                        unit=params.unit,
                        valid_from=ctx.started_at,
                        lineage_json={
                            "raw_sha256": std.metadata_json.get("raw_sha256"),
                            "standardize": "csv_passthrough_v1",
                        },
                    )
                )

        return CuratedWriteBatch(observations=observations)

    def _curated_from_raster(
        self,
        ctx: LoaderContext,
        std: StandardizedAsset,
        grid_result: LoaderRunResult,
        params: GhsPopLoaderParams,
    ) -> CuratedWriteBatch:
        """Run exactextract ``sum`` zonal stats per grid cell.

        Per ``05_DATA_PIPELINE.md`` "Tooling": exactextract gives
        pixel-area-weighted overlap (the geospatial standard for
        accurate raster-vector aggregation), avoiding centroid-only
        / pixel-count errors.

        Per ``19_POPULATION_VERTICAL_SLICE.md`` claim 11: this is the
        single reprojection step in the pipeline — cell geometries
        are reprojected to the raster CRS for the overlay; the
        raster is NOT reprojected.

        NoData policy: cells whose intersected pixels are ALL nodata
        produce NO observation row (not a zero-valued one). Mixed
        cells sum the valid pixels only. exactextract handles both
        natively.
        """
        import geopandas as gpd
        import shapely.wkb
        from exactextract import exact_extract

        cells = list(grid_result.applied["features"])
        if not cells:
            return CuratedWriteBatch(observations=[])

        raster_crs_str = std.metadata_json.get("crs")
        if raster_crs_str is None:
            raise ValueError(
                "GhsPopLoader._curated_from_raster: standardized COG "
                "has no CRS metadata; cannot project cell geometries "
                "for zonal stats. Re-fetch the source raster."
            )

        # Build a GeoDataFrame in cell-native CRS (EPSG:4326 per
        # ``05_DATA_PIPELINE.md`` "Standardized" — vectors land in
        # WGS84) and reproject to the raster CRS for the overlay.
        # exactextract takes a FeatureSource OR a GeoDataFrame and
        # iterates feature-sequentially. Reprojecting on our side
        # keeps the architecture's "exactly one reprojection step"
        # invariant clear (Codex M6 + 19_POPULATION_VERTICAL_SLICE.md
        # claim 11).
        geoms_4326 = [
            shapely.wkb.loads(bytes.fromhex(c.geometry_wkb_hex)) for c in cells
        ]
        gdf = gpd.GeoDataFrame(
            {"_cell_index": list(range(len(cells)))},
            geometry=geoms_4326,
            crs="EPSG:4326",
        )
        if str(gdf.crs) != raster_crs_str:
            gdf = gdf.to_crs(raster_crs_str)

        # ``ops="sum"`` → area-weighted sum of pop pixels per cell;
        # nodata pixels skipped natively. ``count`` lets us detect
        # all-nodata cells and skip emitting an observation row
        # (M7_PLAN.md slice 1 NoData policy).
        results = exact_extract(
            rast=str(std.path),
            vec=gdf,
            ops=["sum", "count"],
            output="pandas",
        )

        observations: list[ObservationWrite] = []
        for cell, (_, row) in zip(cells, results.iterrows(), strict=True):
            pixel_count = float(row.get("count", 0) or 0)
            # All-nodata or zero-coverage cell → emit nothing. Per
            # M7_PLAN.md slice 1 NoData policy.
            if pixel_count == 0:
                continue
            value = float(row.get("sum", 0.0) or 0.0)
            observations.append(
                ObservationWrite(
                    feature_id=cell.id,
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    attribute_key=params.attribute_key,
                    value_type="numeric",
                    value_numeric=float(value),
                    unit=params.unit,
                    valid_from=ctx.started_at,
                    lineage_json={
                        "raw_sha256": std.metadata_json.get("raw_sha256"),
                        "standardize": "rio_cogeo_v1",
                        "stats_method": "exactextract:sum",
                        "raster_crs": raster_crs_str,
                    },
                )
            )

        return CuratedWriteBatch(observations=observations)


# Silence "unused" lint for IDs imported only for re-export
_ = (DataSourceId, IngestionRunId, UUID)


__all__ = [
    "GhsPopExpectations",
    "GhsPopLoader",
    "GhsPopLoaderParams",
]
