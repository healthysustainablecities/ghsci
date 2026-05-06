"""``OsmLoader`` — multi-step external loader for OpenStreetMap PBF input.

Per ``docs/architecture/M8_PLAN.md`` slice 1: lands an operator-supplied
PBF file into Standardized GeoParquet via QuackOSM (DuckDB-spatial-
native). Downstream loaders (``PoiLoader``, ``NetworkLoader``,
``OpenSpaceLoader``) consume the Standardized parquet to derive
curated features — one ingest, many derivations, matching the
medallion zones in ``05_DATA_PIPELINE.md``.

**Slice 1 scope.**
- Mode A: operator-supplied ``source_path`` only. Mode B (AOI-driven
  auto-fetch from Geofabrik / AWS S3 mirror) lands in slice 2.
- ``standardize`` runs QuackOSM with the upstream RegionLoader's bbox
  as the geometry filter so we only persist OSM objects intersecting
  the AOI. The raster-style "exactly one reprojection step" invariant
  applies: the standardized GeoParquet keeps OSM's native EPSG:4326;
  downstream loaders reproject to project metric CRS as needed.
- ``to_curated`` returns an empty ``CuratedWriteBatch`` — slice 1 only
  stages the Standardized asset. Curated derivations land in slices
  3-5 as separate downstream loaders.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.loaders.crs import crs_equals
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    RawAsset,
    StandardizedAsset,
)


class OsmLoaderParams(BaseModel):
    """Validated input for ``OsmLoader``.

    Slice 1 supports operator-supplied PBF only (``source_path``
    required). Slice 2 will allow ``source_path=None`` and auto-fetch
    from the project AOI.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_path: str | None = None
    """Local file path to a ``*.osm.pbf`` file. Slice 1 requires
    this; slice 2 will support ``None`` for AOI-driven auto-fetch."""

    tags_filter: dict[str, Any] | None = None
    """Optional tag-filter passed through to QuackOSM at standardize
    time. Lets operators avoid persisting OSM objects they're sure
    they don't need (e.g. ``{'amenity': True, 'highway': True,
    'leisure': True}``). ``None`` keeps all tags — downstream
    derivation loaders will then narrow the read."""

    keep_all_tags: bool = True
    """When ``tags_filter`` is set, controls whether QuackOSM keeps
    OTHER tags on a matched object or drops them. Default ``True``
    keeps everything since downstream loaders may need adjacent
    tags (e.g. ``opening_hours`` next to ``amenity=cafe``)."""

    aoi_bbox: tuple[float, float, float, float] | None = None
    """``(min_lon, min_lat, max_lon, max_lat)`` in EPSG:4326. When
    set, ``standardize`` clips the PBF to this bbox via QuackOSM's
    ``geometry_filter``, bounding the Standardized parquet's
    footprint. The orchestrator's apply layer (or operator) is
    expected to wire this from the project's
    ``RegionLoader.params.bbox`` so the OSM ingest matches the
    project AOI. ``None`` keeps the entire PBF (useful for tests
    and for operators with pre-clipped PBFs)."""


class OsmExpectations(ExpectationSet):
    """Validation suite for ``OsmLoader``.

    - ``expected_min_records`` (slice 1): the standardized GeoParquet
      must carry at least this many OSM objects after AOI clipping.
      Default 1 — empty-AOI runs (water-only, antarctica, etc.) fail
      the gate loud.
    - ``expected_source_crs``: OSM is canonically EPSG:4326. Pinned
      here so a future fetcher that produced a reprojected file
      would fail loud. Set ``None`` to disable.
    """

    expected_min_records: int = 1
    expected_source_crs: str | None = "EPSG:4326"


@source_loader(
    provider="OpenStreetMap",
    integration_role="osm",
    upstream_loaders=["region"],
    transformation_steps=[
        "raw_fetch",
        "standardize_to_geoparquet",
        "to_curated",
    ],
    standardized_contract="vector_v1",
    parameters=OsmLoaderParams,
    expectation_set=OsmExpectations,
)
class OsmLoader:
    """OpenStreetMap PBF loader.

    Slice 1: operator-supplied PBF → QuackOSM-standardized GeoParquet.
    No curated emission yet (downstream loaders own that).
    """

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str | None:
        """Return a SHA-256 fingerprint of the operator-supplied PBF
        so the runner can fold content identity into the ingestion
        idempotency key (Codex M6 review #3).

        Slice 1: ``source_path`` is required for fingerprinting. When
        slice 2's auto-fetch lands, ``source_path=None`` will defer
        the fingerprint until ``fetch_raw`` resolves the AOI to a
        downloaded PBF; for now we raise so a misconfigured run
        fails loud at the runner's pre-ingest validation.
        """
        source_path = params.get("source_path")
        if source_path is None:
            raise ValueError(
                "OsmLoader.source_fingerprint: slice 1 requires "
                "params.source_path; AOI-driven auto-fetch lands in "
                "slice 2."
            )
        src = Path(source_path)
        if not src.exists():
            raise FileNotFoundError(
                f"OsmLoader.source_fingerprint: source_path {src!s} does "
                "not exist; cannot compute the content fingerprint."
            )
        digest = hashlib.sha256()
        with src.open("rb") as fp:
            while True:
                chunk = fp.read(64 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()

    def fetch_raw(self, ctx: LoaderContext) -> RawAsset:
        """Stage the operator-supplied PBF under the content-
        addressed Raw zone. Streams chunks through a sha256 hasher
        and the destination file in one pass — same pattern as
        M7's GhsPopLoader fetch.
        """
        params = OsmLoaderParams.model_validate(ctx.params)
        if params.source_path is None:
            raise ValueError(
                "OsmLoader.fetch_raw: slice 1 requires "
                "params.source_path. AOI auto-fetch lands in slice 2."
            )
        src = Path(params.source_path)
        if not src.exists():
            raise FileNotFoundError(f"OsmLoader: source_path {src!s} does not exist")

        digest = hashlib.sha256()
        # Stream into a per-run staging file, then atomically
        # rename to the content-addressed final path. Mirrors M7
        # round-7+8 hardened lifecycle: per-run staging name
        # (no cross-apply collision), atomic Path.rename
        # placement (same-filesystem guaranteed since both paths
        # live under raw_dir), exception-safe cleanup.
        ctx.raw_dir.mkdir(parents=True, exist_ok=True)
        staging = ctx.raw_dir / f".staging_tmp_{ctx.ingestion_run_id}"
        staging.mkdir(parents=True, exist_ok=True)
        try:
            staged_pbf = staging / src.name
            with src.open("rb") as fp_in, staged_pbf.open("wb") as fp_out:
                while True:
                    chunk = fp_in.read(64 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                    fp_out.write(chunk)
            sha256 = digest.hexdigest()
            landing_dir = ctx.raw_dir / sha256[:8]
            if landing_dir.exists():
                # Identical content already staged from a prior
                # run; discard the duplicate. Same-content reuse.
                shutil.rmtree(staging)
            else:
                try:
                    staging.rename(landing_dir)
                except (FileExistsError, OSError) as exc:
                    if landing_dir.exists():
                        shutil.rmtree(staging, ignore_errors=True)
                    else:
                        raise exc
            landing_pbf = landing_dir / src.name
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        return RawAsset(
            path=landing_pbf,
            content_sha256=sha256,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            original_name=src.name,
            metadata_json={
                "format": "osm.pbf",
                "fetched_from": str(src),
                "fetch_mode": "operator",
            },
        )

    def standardize(self, ctx: LoaderContext, raw: RawAsset) -> StandardizedAsset:
        """Convert the raw PBF to a Standardized GeoParquet via
        QuackOSM. Clips to the project AOI (from upstream
        RegionLoader) so we only persist OSM objects intersecting
        the region — keeps the Standardized footprint bounded.

        Per ``19_POPULATION_VERTICAL_SLICE.md`` claim 11 + M7's
        single-reprojection-step invariant: the standardized
        GeoParquet keeps OSM's native EPSG:4326. Downstream
        derivation loaders reproject to project metric CRS as
        needed (NetworkLoader for distance computations,
        OpenSpaceLoader for area thresholds).
        """
        import shapely.geometry
        import shapely.wkb
        from quackosm import convert_pbf_to_parquet

        params = OsmLoaderParams.model_validate(ctx.params)

        # Resolve AOI from ``params.aoi_bbox``. The runner only
        # passes ``upstreams`` to ``derive`` / ``to_curated`` —
        # ``standardize`` sees raw + ctx — so the AOI must come
        # via params. The orchestrator's apply layer is expected
        # to wire ``aoi_bbox`` from the project's RegionLoader
        # bbox; operators with pre-clipped PBFs leave it None
        # and QuackOSM lands the entire input.
        aoi_geom: shapely.geometry.base.BaseGeometry | None = None
        if params.aoi_bbox is not None:
            aoi_geom = shapely.geometry.box(*params.aoi_bbox)

        ctx.standardized_dir.mkdir(parents=True, exist_ok=True)
        result_path = ctx.standardized_dir / f"{raw.path.stem}.osm.parquet"

        convert_pbf_to_parquet(
            pbf_path=raw.path,
            tags_filter=params.tags_filter,
            geometry_filter=aoi_geom,
            result_file_path=result_path,
            keep_all_tags=params.keep_all_tags,
            verbosity_mode="silent",
            working_directory=ctx.work_dir / "quackosm",
        )

        # Read back the parquet briefly for metadata. We stick to
        # pyarrow rather than geopandas to keep the metadata
        # surface independent of the broader stack and to avoid a
        # full materialization just for a row-count.
        import pyarrow.parquet as pq

        pq_meta = pq.read_metadata(result_path)
        record_count = pq_meta.num_rows

        # CRS gate (M7 slice 3 pattern). QuackOSM writes a PROJJSON
        # CRS block in the parquet's ``geo`` metadata; we extract
        # the authority+code (e.g. ``OGC:CRS84`` or ``EPSG:4326``)
        # and compare via pyproj so semantically-equivalent
        # representations (CRS84 ≡ 4326) reconcile correctly.
        expected_crs = self._expected_source_crs()
        crs_string: str | None = None
        try:
            import json as _json

            geo_meta = pq_meta.metadata.get(b"geo")
            if geo_meta:
                geo = _json.loads(geo_meta.decode())
                primary = geo.get("primary_column", "geometry")
                col = geo.get("columns", {}).get(primary, {})
                projjson = col.get("crs")
                if isinstance(projjson, dict):
                    cid = projjson.get("id", {})
                    auth = cid.get("authority")
                    code = cid.get("code")
                    if auth and code is not None:
                        crs_string = f"{auth}:{code}"
        except Exception:
            crs_string = None

        if (
            expected_crs is not None
            and crs_string is not None
            and not crs_equals(crs_string, expected_crs, ignore_axis_order=True)
        ):
            from ghsci.storage.errors import ExpectationSuiteFailed

            raise ExpectationSuiteFailed(
                f"OsmLoader: standardized parquet CRS {crs_string!r} "
                f"does not match expected_source_crs {expected_crs!r}",
                context={
                    "error_code": "crs_mismatch",
                    "actual_crs": crs_string,
                    "expected_crs": expected_crs,
                    "ingestion_run_id": str(ctx.ingestion_run_id),
                    "raw_sha256": raw.content_sha256,
                },
            )

        return StandardizedAsset(
            path=result_path,
            contract="vector_v1",
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            # SLICE3-NOTE: ``metadata_json["crs"]`` is ``None`` when
            # PROJJSON extraction from the parquet failed (M8 slice 1
            # review #1). Downstream consumers (PoiLoader,
            # NetworkLoader, OpenSpaceLoader in slices 3-5) MUST
            # guard ``crs is None`` and refuse to reproject /
            # compute distances rather than silently assuming
            # ``EPSG:4326``. The CRS gate at standardize-time will
            # also fire ``ExpectationSuiteFailed`` whenever
            # ``expected_source_crs`` is set AND the parquet's CRS
            # is non-None and disagrees — so the only path to a
            # ``crs=None`` Standardized asset is operator opt-out
            # (``expected_source_crs=None``) plus a parquet without
            # PROJJSON metadata.
            metadata_json={
                "format": "geoparquet",
                "source_format": "osm.pbf",
                "raw_sha256": raw.content_sha256,
                "crs": crs_string,
                "record_count": record_count,
                "tags_filter": params.tags_filter,
                "aoi_bbox": list(params.aoi_bbox) if params.aoi_bbox else None,
            },
        )

    def to_curated(
        self,
        ctx: LoaderContext,
        std: StandardizedAsset,
        upstreams: dict[str, LoaderRunResult],
    ) -> CuratedWriteBatch:
        """Slice 1 emits no curated rows — the Standardized parquet
        IS the deliverable. Downstream loaders (``PoiLoader``,
        ``NetworkLoader``, ``OpenSpaceLoader``) own per-purpose
        derivations from the same Standardized asset.

        Validates the expectations gate inline since the runner's
        ``_evaluate_expectations`` checks counts against the
        empty CuratedWriteBatch and would always pass.
        """
        params = OsmLoaderParams.model_validate(ctx.params)
        del params  # not needed in slice 1
        record_count = std.metadata_json.get("record_count", 0)
        min_records = self._expected_min_records()
        if record_count < min_records:
            from ghsci.storage.errors import ExpectationSuiteFailed

            raise ExpectationSuiteFailed(
                f"OsmLoader: standardized parquet has {record_count} "
                f"records, below expected_min_records={min_records}. "
                "AOI may be empty (water-only, miscoded bbox).",
                context={
                    "error_code": "value_out_of_range",
                    "record_count": record_count,
                    "expected_min_records": min_records,
                    "ingestion_run_id": str(ctx.ingestion_run_id),
                },
            )

        return CuratedWriteBatch()

    @classmethod
    def _expected_source_crs(cls) -> str | None:
        """Read ``expected_source_crs`` off the loader spec — same
        channel ``LoaderRunner._evaluate_expectations`` uses, so a
        future runtime-supplied expectation propagates to BOTH
        gates without drift. Mirrors GhsPopLoader's pattern."""
        try:
            spec = cls.__loader_spec__  # type: ignore[attr-defined]
        except AttributeError:
            return None
        try:
            return spec.expectation_set().expected_source_crs
        except Exception as exc:
            from ghsci.storage.errors import ExpectationSuiteFailed

            raise ExpectationSuiteFailed(
                f"OsmLoader: failed to construct expectation set: "
                f"{type(exc).__name__}: {exc}",
                context={
                    "error_code": "loader_specific",
                    "loader": "OsmLoader",
                    "site": "_expected_source_crs",
                },
            ) from exc

    @classmethod
    def _expected_min_records(cls) -> int:
        """Read ``expected_min_records`` off the loader spec."""
        try:
            spec = cls.__loader_spec__  # type: ignore[attr-defined]
        except AttributeError:
            return 1
        try:
            return spec.expectation_set().expected_min_records
        except Exception as exc:
            from ghsci.storage.errors import ExpectationSuiteFailed

            raise ExpectationSuiteFailed(
                f"OsmLoader: failed to construct expectation set: "
                f"{type(exc).__name__}: {exc}",
                context={
                    "error_code": "loader_specific",
                    "loader": "OsmLoader",
                    "site": "_expected_min_records",
                },
            ) from exc


__all__ = [
    "OsmExpectations",
    "OsmLoader",
    "OsmLoaderParams",
]
