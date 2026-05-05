"""``GhsPopLoader`` — multi-step external loader for population data.

Per ``docs/architecture/19_POPULATION_VERTICAL_SLICE.md`` "Inputs"
and ``05_DATA_PIPELINE.md`` "Multi-step external loader (GhsPopLoader)":
the loader fetches population data, standardizes it, and writes
per-grid_cell observations.

**v1 input format**: CSV with two columns ``cell_record_ref,population``
where ``cell_record_ref`` matches a grid_cell's ``source_record_ref``
(e.g. ``cell_0_0``). The architecture target is the GHS-POP raster
(GeoTIFF in Mollweide, zonal-stats via exactextract). v1 ships a
CSV-driven path so the population vertical slice can run without the
rasterio + rio-cogeo + exactextract toolchain; the raster path is a
follow-up slice that swaps the ``standardize`` and ``to_curated``
implementations without changing the loader contract.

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
    """Local file path to the source CSV. v1 supports local files
    only; HTTP fetch via httpx + ETag/Last-Modified caching is a
    follow-up. The runner verifies the file exists at fetch time."""

    format: str = "csv"
    """Currently the only supported format. v1.x adds ``raster``
    (COG via rasterio + zonal-stats via exactextract). Validated
    against a closed enum below."""

    attribute_key: str = "population_total"
    """Observation ``attribute_key`` produced for each grid_cell.
    Recommended key per
    ``19_POPULATION_VERTICAL_SLICE.md`` "Curated observations"."""

    unit: str = "people"

    @model_validator(mode="after")
    def _supported_format(self) -> GhsPopLoaderParams:
        if self.format != "csv":
            raise ValueError(
                f"GhsPopLoader v1 only supports format='csv'; got "
                f"{self.format!r}. format='raster' lands when the "
                "rasterio + exactextract toolchain is wired."
            )
        return self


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
            metadata_json={"format": "csv", "fetched_from": str(src)},
        )

    def standardize(self, ctx: LoaderContext, raw: RawAsset) -> StandardizedAsset:
        # v1 CSV path: copy raw into the Standardized zone unchanged.
        # (Real GHS-POP raster: rasterio + rio-cogeo would convert to
        # a validated COG here; this placeholder keeps the loader
        # contract intact while the toolchain isn't wired.)
        standardized_path = ctx.standardized_dir / raw.path.name
        standardized_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(raw.path, standardized_path)
        return StandardizedAsset(
            path=standardized_path,
            contract="raster_v1",  # nominal; v1 carries CSV bytes
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            metadata_json={
                "format": "csv",
                "v1_note": "CSV placeholder; real raster_v1 lands with rasterio",
                "raw_sha256": raw.content_sha256,
            },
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

        # source_record_ref → grid_cell FeatureRow lookup.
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
                    # The architecture quarantines records that
                    # don't map to a known feature. Slice 5 doesn't
                    # have the quarantine evaluator yet — skip
                    # silently and emit zero observations for those
                    # cells. Slice 5.x wires
                    # catalog.ingestion_quarantine routing.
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


# Silence "unused" lint for IDs imported only for re-export
_ = (DataSourceId, IngestionRunId, UUID)


__all__ = [
    "GhsPopExpectations",
    "GhsPopLoader",
    "GhsPopLoaderParams",
]
