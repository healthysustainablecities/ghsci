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

**Multi-tile inputs (M7 slice 2).** ``source_path`` may also point
at a directory containing ``*.tif`` / ``*.tiff`` tiles (the legacy
GHS-POP distribution format — e.g. ``GHS_POP_E2020_GLOBE_R2022A_*``
files split by row/column). In that case standardize mosaics the
tiles into a single COG before downstream consumers see it; raw and
standardized lineage carry the tile inventory (per-tile sha + name)
so the deterministic idempotency key catches changes to ANY tile.

The loader produces ``observation`` rows on grid_cell features with
``attribute_key="population_total"`` and ``unit="people"`` per the
architecture's recommended observation key naming.
"""

from __future__ import annotations

import csv
import hashlib
import shutil
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from ghsci.loaders.crs import crs_equals as _crs_equals_shared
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

    min_value_threshold: float | None = None
    """Drop observations whose aggregated value falls below this
    threshold. Default ``None`` emits an observation for every cell
    that has any valid pixel data. Legacy v0 uses ``1.0`` as
    ``pop_min_threshold`` to exclude grid cells with population
    below 1 person from analysis (matches the YAML param of the
    same name).

    Filter applies to the post-aggregation value (after exactextract
    sum / centroid sample / round). Observations below the threshold
    produce NO row — same contract as the all-nodata case. Affects
    region-level rollups computed from observations because dropped
    cells contribute zero rather than a small positive value."""

    aggregation_method: Literal["exactextract_sum", "centroid_sample"] = (
        "exactextract_sum"
    )
    """Raster→cell aggregation strategy.

    - ``"exactextract_sum"`` (default, recommended): area-weighted
      sum across pixel/cell intersection. The geospatial standard
      for accurate raster-vector aggregation per
      ``05_DATA_PIPELINE.md``. Use for new analyses.
    - ``"centroid_sample"``: read the raster pixel value at each
      cell's centroid, round to int. Reproduces legacy v0 GHS-POP
      handling exactly (M10.6.4 parity finding: 96.3% of cells
      match legacy's published ``pop_est`` to the integer). Use
      when reproducing legacy v0 numbers is the goal — typically
      via the population loader's ``__legacy`` indicator chain.

    The two methods diverge by ~6% on Las Palmas (Δ +6.4% with
    exactextract). The divergence is structural, not a bug — they
    answer different questions about the cell/raster relationship.
    """

    @model_validator(mode="after")
    def _supported_format(self) -> GhsPopLoaderParams:
        if self.format is not None and self.format not in ("csv", "raster"):
            raise ValueError(
                f"GhsPopLoader: unsupported format={self.format!r}; "
                "expected 'csv' or 'raster' (or None to auto-detect)."
            )
        return self

    def resolved_format(self) -> str:
        """Auto-detect from extension if ``format`` is None.

        For directory inputs (M7 slice 2 multi-tile mosaic), the
        format is always ``raster`` — a directory of CSVs has no
        useful semantic for this loader.
        """
        if self.format is not None:
            return self.format
        path = Path(self.source_path)
        if path.is_dir():
            return "raster"
        suffix = path.suffix.lower()
        if suffix == ".csv":
            return "csv"
        if suffix in (".tif", ".tiff"):
            return "raster"
        raise ValueError(
            f"GhsPopLoader: cannot auto-detect format from "
            f"{self.source_path!r} (extension={suffix!r}). Set "
            "params.format explicitly to 'csv' or 'raster'."
        )


_TIFF_SUFFIXES = (".tif", ".tiff", ".TIF", ".TIFF")


def _collect_tile_paths(src: Path) -> list[Path]:
    """Return the list of GeoTIFF tiles to ingest, sorted by name.

    - Single file → ``[src]``.
    - Directory → every ``*.tif`` / ``*.tiff`` immediately inside,
      sorted by name. Raises ``FileNotFoundError`` if zero tiles
      are found (likely a misconfiguration).

    Sub-directories are NOT recursed in slice 2 — the legacy
    distribution puts all tiles at one level. Recursive discovery
    is a v1.x extension if a deeper layout shows up.
    """
    if src.is_file():
        return [src]
    if not src.is_dir():
        raise FileNotFoundError(
            f"GhsPopLoader: source_path {src!s} is neither file nor directory"
        )
    tiles = sorted(
        p for p in src.iterdir() if p.is_file() and p.suffix in _TIFF_SUFFIXES
    )
    if not tiles:
        raise FileNotFoundError(
            f"GhsPopLoader: source_path {src!s} is a directory but contains "
            f"no .tif / .tiff tiles. Multi-tile mosaic input requires at "
            "least one tile."
        )
    return tiles


def _crs_equals(a: str | None, b: str | None) -> bool:
    """Strict (axis-order-aware) CRS equality for raster pipelines.

    Thin wrapper over ``ghsci.loaders.crs.crs_equals`` with
    ``ignore_axis_order=False`` so a raster declared in
    ``EPSG:4326`` (lat/lon) and one declared in ``OGC:CRS84``
    (lon/lat) are treated as DIFFERENT — for raster zonal stats
    against grid-cell vectors the axis order is a real
    correctness concern. Reuses the shared helper so the
    parsing/fallback semantics stay consistent with
    ``OsmLoader._curated_from_raster``'s axis-order-agnostic
    counterpart."""
    return _crs_equals_shared(a, b, ignore_axis_order=False)


def _hash_tile_set(tiles: list[Path]) -> str:
    """Deterministic content fingerprint over a tile set.

    Hashes ``\\n``-joined ``"<name>\\t<sha256(file)>"`` rows, sorted
    by name. The same set of tile bytes always produces the same
    hash; renaming a tile or replacing any tile's content changes
    the hash. Single-file inputs: equivalent to ``sha256(content)``
    when the set has one entry, but not byte-equivalent — the
    name+sha framing is consistent for both branches.
    """
    parts: list[str] = []
    for tile in tiles:
        h = hashlib.sha256(tile.read_bytes()).hexdigest()
        parts.append(f"{tile.name}\t{h}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


class GhsPopExpectations(ExpectationSet):
    """Validation suite for the population loader.

    - ``expected_min_observations`` (inherited): zero-observation
      runs (empty CSV, all rows referencing unknown cell_refs, or
      a raster whose every cell is all-nodata) fail the gate.
    - ``expected_source_crs`` (M7 slice 3): when set, the
      standardized COG's CRS MUST match exactly; mismatch raises
      ``ExpectationSuiteFailed`` with ``error_code='crs_mismatch'``
      diagnostic context. ``None`` (default) accepts any CRS — for
      operators who pre-fetch GHS-POP and trust the embedded CRS,
      or for tests that don't carry CRS expectations.

    The CRS check fires inside ``standardize`` (rather than after
    ``to_curated``) because a wrong-CRS raster would otherwise
    silently project cells through a wrong transformation and emit
    plausible-but-incorrect zonal sums. Per
    ``19_POPULATION_VERTICAL_SLICE.md`` "Reprojection policy" the
    architecture treats CRS as a hard contract, not a soft hint.
    """

    expected_min_observations: int = 1
    expected_source_crs: str | None = None

    expected_min_total_population: float = 0.0
    """Reject runs whose summed ``population_total`` observations
    are not strictly greater than this value. Default ``0.0`` means
    "the run must produce a positive aggregate" (legacy
    ``_04_create_population_grid.py:148-154`` sanity gate). Set to a
    higher floor for projects with known-large populations to
    catch silently-degraded data; set negative to disable."""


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
        # Single CSV: hash the bytes (preserves M5 fingerprint shape).
        # Single GeoTIFF or directory of tiles (M7 slice 2): hash the
        # ordered (name, sha) tile set so any tile change invalidates
        # the key.
        if src.is_file() and src.suffix.lower() == ".csv":
            return hashlib.sha256(src.read_bytes()).hexdigest()
        return _hash_tile_set(_collect_tile_paths(src))

    def fetch_raw(self, ctx: LoaderContext) -> RawAsset:
        params = GhsPopLoaderParams.model_validate(ctx.params)
        src = Path(params.source_path)
        if not src.exists():
            raise FileNotFoundError(f"GhsPopLoader: source_path {src!s} does not exist")

        fmt = params.resolved_format()

        # Single CSV: legacy fast path — hash bytes, copy file.
        if src.is_file() and fmt == "csv":
            sha256 = hashlib.sha256(src.read_bytes()).hexdigest()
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

        # Raster: single tile or multi-tile directory. Stage every
        # tile under raw_dir/<set_sha_prefix>/ preserving names.
        # RawAsset.path points at that staging directory; standardize
        # walks it to mosaic. (M7 slice 2.)
        #
        # Read each tile EXACTLY ONCE in this method: stream the
        # bytes through (a) a per-tile sha256 hasher AND (b) a
        # parallel write to the staging file in 64 KiB chunks. The
        # set sha is then composed from the per-tile shas without
        # re-reading. Pre-fix (M5/M6) this method called
        # _hash_tile_set (reads all tiles), then re-hashed each tile
        # inline to build the inventory — three full sequential
        # reads per ingest on multi-GB GHS-POP tile sets.
        # (M7 review round 6 #B1.)
        #
        # Staging-directory hardening (M7 review round 7):
        # - Per-ingestion-run staging dir name so two concurrent
        #   applies on the same project don't clobber each other's
        #   partial writes (the v1 single-writer-per-project rule
        #   gives belt-and-suspenders here).
        # - try/finally wraps the read-write pipeline so a mid-
        #   stream failure (ENOSPC, IOError) doesn't leak a
        #   partially-staged tile that future runs would silently
        #   include in their hash + mosaic.
        # - shutil.move (not Path.rename) for the final placement so
        #   raw_dir on a different filesystem mount than the source
        #   tiles falls back to copy+delete instead of raising
        #   EXDEV.
        tiles = _collect_tile_paths(src)
        per_tile_sha: list[tuple[str, str]] = []
        set_sha_temp_dir = ctx.raw_dir / f".staging_tmp_{ctx.ingestion_run_id}"
        set_sha_temp_dir.mkdir(parents=True, exist_ok=True)
        try:
            for tile in tiles:
                tmp_target = set_sha_temp_dir / tile.name
                digest = hashlib.sha256()
                with tile.open("rb") as fp_in, tmp_target.open("wb") as fp_out:
                    while True:
                        chunk = fp_in.read(64 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                        fp_out.write(chunk)
                per_tile_sha.append((tile.name, digest.hexdigest()))
            set_sha = hashlib.sha256(
                "\n".join(f"{n}\t{h}" for n, h in per_tile_sha).encode("utf-8")
            ).hexdigest()
            landing_dir = ctx.raw_dir / set_sha[:8]
            # Use ``Path.rename`` instead of ``shutil.move`` for the
            # staging→landing placement. Both directories are
            # children of ``raw_dir`` so they're guaranteed
            # co-located (same filesystem) — Path.rename is atomic
            # in that case AND raises ``FileExistsError`` /
            # ``OSError(ENOTEMPTY)`` on directory collision rather
            # than silently misdirecting the move INSIDE the
            # existing target (the surprising shutil.move behavior
            # M7 review round 8 caught).
            #
            # If the landing dir already exists (prior identical
            # ingest, or a concurrent worker beat us in the same
            # process under v1.x multi-writer scenarios) we just
            # discard our duplicate staged copies — Raw is
            # content-addressed by sha so the prior win is
            # equivalent to what we would have written.
            if landing_dir.exists():
                shutil.rmtree(set_sha_temp_dir)
            else:
                try:
                    set_sha_temp_dir.rename(landing_dir)
                except (FileExistsError, OSError) as exc:
                    # Race: another worker created landing_dir
                    # between the existence check above and the
                    # rename. Discard our staging copies; the
                    # other worker's content is byte-identical
                    # by construction (same set_sha).
                    if landing_dir.exists():
                        shutil.rmtree(set_sha_temp_dir, ignore_errors=True)
                    else:
                        # Some other rename failure — propagate.
                        raise exc
        except Exception:
            # Mid-stream failure: tear down the partial staging
            # dir so the next run doesn't ingest a half-written
            # tile under the wrong sha.
            shutil.rmtree(set_sha_temp_dir, ignore_errors=True)
            raise
        tile_inventory: list[dict[str, str]] = [
            {"name": name, "sha256": sha} for name, sha in per_tile_sha
        ]
        return RawAsset(
            path=landing_dir,
            content_sha256=set_sha,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            original_name=src.name,
            metadata_json={
                "format": "raster",
                "fetched_from": str(src),
                "tile_count": len(tiles),
                "tiles": tile_inventory,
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
        """COG-ify the input GeoTIFF(s) via rio-cogeo. Single-tile
        inputs translate directly. Multi-tile (directory) inputs
        are mosaicked first (M7 slice 2), then translated. Records
        CRS, nodata, band/dimension metadata + tile count.

        The raster keeps its source CRS — reprojection happens
        once, at ``to_curated`` (per
        ``19_POPULATION_VERTICAL_SLICE.md`` claim 11).

        Mosaic note: ``rasterio.merge.merge`` loads the raster
        windows into memory for the merge. Globally that would
        OOM; v1 documents the per-project bbox-windowing pattern
        in ``05_DATA_PIPELINE.md:48`` for the read step. Slice 2
        merges the full tile set up-front (operator-supplied tile
        sets are typically already pre-clipped to the project AOI);
        bbox-window-aware mosaicking is a v1.x optimization.
        """
        import rasterio
        from rasterio.merge import merge as rio_merge
        from rio_cogeo.cogeo import cog_translate
        from rio_cogeo.profiles import cog_profiles

        # Discover tiles. raw.path may be a single file (M7 slice 1)
        # or a staging directory (slice 2 multi-tile).
        tiles = _collect_tile_paths(raw.path)
        ctx.standardized_dir.mkdir(parents=True, exist_ok=True)

        # Track every intermediate temp file we create so the
        # cleanup below is exception-safe even if cog_translate
        # raises. Pre-fix the cleanup only ran on happy path,
        # leaking ``mosaic_tmp.tif`` / ``nodata_fix_tmp.tif`` into
        # the standardized dir on failed runs.
        intermediates: list[Path] = []
        try:
            if len(tiles) == 1:
                cog_input = tiles[0]
                stem = cog_input.stem
            else:
                mosaic_tmp = ctx.standardized_dir / f"{raw.path.name}.mosaic_tmp.tif"
                intermediates.append(mosaic_tmp)
                # Open tiles defensively so a mid-list failure
                # (e.g. tile 3 of 6 is corrupt) doesn't leak the
                # already-opened handles. List comprehension
                # would raise atomically and lose the partial
                # references. (M7 review round 5 #B2.)
                srcs: list[Any] = []
                try:
                    for t in tiles:
                        srcs.append(rasterio.open(t))
                except Exception:
                    for s in srcs:
                        s.close()
                    raise
                try:
                    # Reject heterogeneous-CRS tile sets BEFORE
                    # merging. ``rasterio.merge.merge`` silently
                    # warps tiles with differing CRS into the
                    # first source's CRS — a misaligned-tile
                    # accident would land plausible-but-wrong
                    # zonal sums downstream with no operator
                    # signal. Use ``_crs_equals`` for pairwise
                    # comparison instead of raw string-set
                    # membership so two tiles tagged ``EPSG:4326``
                    # but differing in embedded WKT (e.g. across
                    # GDAL minor versions) reconcile correctly —
                    # pure string-equal would false-positive on
                    # legitimately homogeneous tile sets. (M7
                    # review round 4 #1.)
                    ref_crs = str(srcs[0].crs) if srcs[0].crs else None
                    # Reject CRS-less tile sets up-front. _crs_equals
                    # treats (None, None) as equal, so without this
                    # check a malformed tile set with no CRS at all
                    # would silently mosaic and emit zonal sums with
                    # no spatial reference. (M7 review round 5 #B1.)
                    if ref_crs is None:
                        from ghsci.storage.errors import (
                            ExpectationSuiteFailed,
                        )

                        raise ExpectationSuiteFailed(
                            "GhsPopLoader: tile set has no CRS metadata "
                            "on the reference tile; multi-tile mosaic "
                            "requires every tile carry a CRS.",
                            context={
                                "error_code": "crs_mismatch",
                                "reference_tile": tiles[0].name,
                                "ingestion_run_id": str(ctx.ingestion_run_id),
                            },
                        )
                    has_mismatch = any(
                        not _crs_equals(str(s.crs) if s.crs else None, ref_crs)
                        for s in srcs
                    )
                    if has_mismatch:
                        from ghsci.storage.errors import (
                            ExpectationSuiteFailed,
                        )

                        per_tile = {
                            t.name: str(s.crs) if s.crs else None
                            for t, s in zip(tiles, srcs, strict=True)
                        }
                        raise ExpectationSuiteFailed(
                            f"GhsPopLoader: tile set has heterogeneous "
                            f"CRS values; multi-tile mosaic requires all "
                            f"tiles share one CRS. Got {per_tile!r}.",
                            context={
                                "error_code": "crs_mismatch",
                                "per_tile_crs": per_tile,
                                "ingestion_run_id": str(ctx.ingestion_run_id),
                            },
                        )
                    mosaic_arr, mosaic_transform = rio_merge(srcs)
                    profile = srcs[0].profile.copy()
                    profile.update(
                        driver="GTiff",
                        height=mosaic_arr.shape[1],
                        width=mosaic_arr.shape[2],
                        transform=mosaic_transform,
                    )
                    if params.raster_nodata is not None:
                        profile["nodata"] = params.raster_nodata
                    with rasterio.open(mosaic_tmp, "w", **profile) as dst:
                        dst.write(mosaic_arr)
                finally:
                    for s in srcs:
                        s.close()
                cog_input = mosaic_tmp
                stem = f"{raw.path.name}.mosaic"

            # Single-tile nodata-override fix-up. Multi-tile path
            # already injected the override into the mosaic
            # profile above. Operators set raster_nodata to work
            # around legacy GHS-POP R2019 tiles whose embedded
            # nodata metadata is wrong/missing; without this
            # rewrite, exactextract reads the (wrong) embedded
            # value at zonal-stats time.
            if len(tiles) == 1 and params.raster_nodata is not None:
                with rasterio.open(cog_input) as ds:
                    embedded = ds.nodata
                if embedded != params.raster_nodata:
                    fixed_tmp = (
                        ctx.standardized_dir / f"{cog_input.stem}.nodata_fix_tmp.tif"
                    )
                    intermediates.append(fixed_tmp)
                    with rasterio.open(cog_input) as src:
                        profile = src.profile.copy()
                        profile["nodata"] = params.raster_nodata
                        data = src.read()
                    with rasterio.open(fixed_tmp, "w", **profile) as dst:
                        dst.write(data)
                    cog_input = fixed_tmp

            standardized_path = ctx.standardized_dir / f"{stem}.cog.tif"
            cog_translate(
                str(cog_input),
                str(standardized_path),
                cog_profiles.get("deflate"),
                in_memory=False,
                quiet=True,
            )
        finally:
            for tmp in intermediates:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        # Best-effort — operator visibility is via
                        # the standardized-dir TTL cleanup.
                        pass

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
                "tile_count": len(tiles),
            }

        # CRS validation gate (M7 slice 3). When the loader's
        # expectation set declares ``expected_source_crs``, we
        # compare against the COG's actual CRS. A mismatch fails
        # the run loud here — silently projecting cells through a
        # wrong CRS would emit plausible-but-incorrect zonal sums
        # downstream. ``ExpectationSuiteFailed`` lands the
        # ingestion_run as ``failed`` with diagnostic context;
        # true per-record quarantine routing requires expanding
        # the CuratedWriteBatch contract and is a follow-up slice.
        expected_crs = self._expected_source_crs()
        if expected_crs is not None and not _crs_equals(crs, expected_crs):
            from ghsci.storage.errors import ExpectationSuiteFailed

            raise ExpectationSuiteFailed(
                f"GhsPopLoader: standardized COG CRS {crs!r} does not "
                f"match expected_source_crs {expected_crs!r}",
                context={
                    "error_code": "crs_mismatch",
                    "actual_crs": crs,
                    "expected_crs": expected_crs,
                    "ingestion_run_id": str(ctx.ingestion_run_id),
                    "raw_sha256": raw.content_sha256,
                },
            )

        return StandardizedAsset(
            path=standardized_path,
            contract="raster_v1",
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            metadata_json=metadata,
        )

    @classmethod
    def _expected_source_crs(cls) -> str | None:
        """Read ``expected_source_crs`` off the loader spec's
        declared ``expectation_set`` factory — same channel the
        runner gate (``LoaderRunner._evaluate_expectations``) uses,
        so any future runtime-supplied expectations propagate to
        BOTH gates without drift. Returning ``None`` disables the
        gate. (M7 review #5.)

        Failure modes:
        - ``AttributeError`` (no ``__loader_spec__``): gate disabled.
        - ``expectation_set()`` raises (e.g. ``pydantic.ValidationError``
          for misconfigured fields): wrapped in
          ``ExpectationSuiteFailed`` with ``error_code='loader_specific'``
          so the runner's exception handling produces a structured
          ``failed`` ingestion_run rather than an opaque traceback.
          (M7 review round 3 #1.)"""
        try:
            spec = cls.__loader_spec__  # type: ignore[attr-defined]
        except AttributeError:
            return None
        try:
            return spec.expectation_set().expected_source_crs
        except Exception as exc:
            from ghsci.storage.errors import ExpectationSuiteFailed

            raise ExpectationSuiteFailed(
                f"GhsPopLoader: failed to construct expectation set: "
                f"{type(exc).__name__}: {exc}",
                context={
                    "error_code": "loader_specific",
                    "loader": "GhsPopLoader",
                    "site": "_expected_source_crs",
                },
            ) from exc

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
        """Aggregate the standardized raster onto grid cells using
        the configured ``aggregation_method``."""
        if params.aggregation_method == "centroid_sample":
            return self._curated_from_raster_centroid(ctx, std, grid_result, params)
        return self._curated_from_raster_exactextract(ctx, std, grid_result, params)

    def _curated_from_raster_exactextract(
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
        # Use _crs_equals (slice 3 helper) instead of raw string
        # equality. ``str(gdf.crs)`` and ``raster_crs_str`` may
        # differ in authority casing or WKT formatting even when
        # they represent the same CRS — raw string-equal would
        # then trigger a no-op reprojection at best, or skip a
        # required reprojection at worst.
        if not _crs_equals(str(gdf.crs), raster_crs_str):
            gdf = gdf.to_crs(raster_crs_str)

        # Open the raster explicitly so we can select the
        # operator-configured band (``raster_band`` defaults to 1
        # for GHS-POP single-band products, but operators ingesting
        # multi-band rasters can target a specific stratum). Without
        # this exact_extract always reads band 1 regardless of param,
        # silently producing wrong results for multi-band inputs.
        import rasterio as _rio
        from exactextract.raster import RasterioRasterSource

        with _rio.open(std.path) as ds:
            if not 1 <= params.raster_band <= ds.count:
                raise ValueError(
                    f"GhsPopLoader: raster_band={params.raster_band} is "
                    f"out of range for {std.path!s} (band_count={ds.count})."
                )
            raster_src = RasterioRasterSource(ds, band_idx=params.raster_band)
            # ``ops="sum"`` → area-weighted sum of pop pixels per cell;
            # nodata pixels skipped natively. ``count`` lets us detect
            # all-nodata cells and skip emitting an observation row
            # (M7_PLAN.md slice 1 NoData policy).
            results = exact_extract(
                rast=raster_src,
                vec=gdf,
                ops=["sum", "count"],
                output="pandas",
            )

        observations: list[ObservationWrite] = []
        total_population = 0.0
        for cell, (_, row) in zip(cells, results.iterrows(), strict=True):
            pixel_count = float(row.get("count", 0) or 0)
            # All-nodata or zero-coverage cell → emit nothing. Per
            # M7_PLAN.md slice 1 NoData policy.
            if pixel_count == 0:
                continue
            value = float(row.get("sum", 0.0) or 0.0)
            # Optional below-threshold filter (legacy
            # pop_min_threshold semantics: drop cells with pop<1).
            if (
                params.min_value_threshold is not None
                and value < params.min_value_threshold
            ):
                continue
            total_population += value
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
                        "raster_band": params.raster_band,
                    },
                )
            )

        # Aggregate sanity gate (M7 slice 4). Mirrors the legacy
        # _04_create_population_grid.py:148-154 check: if the run
        # produced observations but their sum is non-positive, the
        # data is likely corrupted (e.g. all-zero pixel values) and
        # downstream indicators would silently divide by zero. Fail
        # loud here. The empty-observations case is caught by the
        # runner's expected_min_observations gate; this complements
        # it for non-empty-but-zero-sum runs.
        if observations:
            min_total = self._expected_min_total_population()
            if total_population <= min_total:
                from ghsci.storage.errors import ExpectationSuiteFailed

                raise ExpectationSuiteFailed(
                    f"GhsPopLoader: total population aggregate "
                    f"{total_population!r} <= expected_min_total_population "
                    f"{min_total!r}; refusing to commit a run with "
                    "non-positive aggregate (likely corrupted source).",
                    context={
                        "error_code": "value_out_of_range",
                        "total_population": total_population,
                        "expected_min_total_population": min_total,
                        "observation_count": len(observations),
                        "ingestion_run_id": str(ctx.ingestion_run_id),
                    },
                )

        return CuratedWriteBatch(observations=observations)

    def _curated_from_raster_centroid(
        self,
        ctx: LoaderContext,
        std: StandardizedAsset,
        grid_result: LoaderRunResult,
        params: GhsPopLoaderParams,
    ) -> CuratedWriteBatch:
        """Sample the raster at each cell's centroid (legacy v0
        method). Cell value = nearest-pixel raster value at the
        centroid coordinate, rounded to the nearest integer.

        Reproduces legacy v0's ``pop_est`` derivation (M10.6.4
        parity finding: 96.3% of cells match legacy exactly).

        NoData policy: a cell whose centroid lands on a pixel
        with the raster's nodata value (or a negative sentinel)
        produces NO observation row — same contract as the
        exactextract path. Cells whose centroid falls outside the
        raster footprint are also skipped.
        """
        import geopandas as gpd
        import numpy as np
        import rasterio
        import shapely.wkb

        cells = list(grid_result.applied["features"])
        if not cells:
            return CuratedWriteBatch(observations=[])

        raster_crs_str = std.metadata_json.get("crs")
        if raster_crs_str is None:
            raise ValueError(
                "GhsPopLoader._curated_from_raster_centroid: standardized "
                "COG has no CRS metadata; cannot project cell centroids "
                "for sampling. Re-fetch the source raster."
            )

        geoms_4326 = [
            shapely.wkb.loads(bytes.fromhex(c.geometry_wkb_hex)) for c in cells
        ]
        gdf = gpd.GeoDataFrame(
            {"_cell_index": list(range(len(cells)))},
            geometry=geoms_4326,
            crs="EPSG:4326",
        )
        if not _crs_equals(str(gdf.crs), raster_crs_str):
            gdf = gdf.to_crs(raster_crs_str)

        observations: list[ObservationWrite] = []
        total_population = 0.0
        with rasterio.open(std.path) as ds:
            if not 1 <= params.raster_band <= ds.count:
                raise ValueError(
                    f"GhsPopLoader: raster_band={params.raster_band} is "
                    f"out of range for {std.path!s} (band_count={ds.count})."
                )
            nodata = (
                params.raster_nodata if params.raster_nodata is not None else ds.nodata
            )
            coords = [(p.x, p.y) for p in gdf.geometry.centroid]
            samples = np.array(
                [s[params.raster_band - 1] for s in ds.sample(coords)],
                dtype=float,
            )

        for cell, raw in zip(cells, samples, strict=True):
            # NoData: configured sentinel (NaN-safe), negative values
            # (defensive — legacy GHS-POP tiles use -200 as nodata),
            # or NaN. Skip these cells entirely (no observation row),
            # matching the exactextract path's all-nodata semantics.
            if np.isnan(raw):
                continue
            if nodata is not None and raw == nodata:
                continue
            if raw < 0:
                continue
            value = float(round(raw))
            # Optional below-threshold filter — same semantics as the
            # exactextract path.
            if (
                params.min_value_threshold is not None
                and value < params.min_value_threshold
            ):
                continue
            total_population += value
            observations.append(
                ObservationWrite(
                    feature_id=cell.id,
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    attribute_key=params.attribute_key,
                    value_type="numeric",
                    value_numeric=value,
                    unit=params.unit,
                    valid_from=ctx.started_at,
                    lineage_json={
                        "raw_sha256": std.metadata_json.get("raw_sha256"),
                        "standardize": "rio_cogeo_v1",
                        "stats_method": "rasterio:centroid_sample",
                        "raster_crs": raster_crs_str,
                        "raster_band": params.raster_band,
                    },
                )
            )

        if observations:
            min_total = self._expected_min_total_population()
            if total_population <= min_total:
                from ghsci.storage.errors import ExpectationSuiteFailed

                raise ExpectationSuiteFailed(
                    f"GhsPopLoader: total population aggregate "
                    f"{total_population!r} <= expected_min_total_population "
                    f"{min_total!r}; refusing to commit a run with "
                    "non-positive aggregate (likely corrupted source).",
                    context={
                        "error_code": "value_out_of_range",
                        "total_population": total_population,
                        "expected_min_total_population": min_total,
                        "observation_count": len(observations),
                        "ingestion_run_id": str(ctx.ingestion_run_id),
                    },
                )

        return CuratedWriteBatch(observations=observations)

    @classmethod
    def _expected_min_total_population(cls) -> float:
        """Read ``expected_min_total_population`` off the loader
        spec's declared ``expectation_set`` factory. Mirrors
        ``_expected_source_crs`` failure-mode handling exactly."""
        try:
            spec = cls.__loader_spec__  # type: ignore[attr-defined]
        except AttributeError:
            return 0.0
        try:
            return spec.expectation_set().expected_min_total_population
        except Exception as exc:
            from ghsci.storage.errors import ExpectationSuiteFailed

            raise ExpectationSuiteFailed(
                f"GhsPopLoader: failed to construct expectation set: "
                f"{type(exc).__name__}: {exc}",
                context={
                    "error_code": "loader_specific",
                    "loader": "GhsPopLoader",
                    "site": "_expected_min_total_population",
                },
            ) from exc


# Silence "unused" lint for IDs imported only for re-export
_ = (DataSourceId, IngestionRunId, UUID)


__all__ = [
    "GhsPopExpectations",
    "GhsPopLoader",
    "GhsPopLoaderParams",
]
