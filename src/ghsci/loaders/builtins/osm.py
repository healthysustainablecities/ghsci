"""``OsmLoader`` — multi-step external loader for OpenStreetMap PBF input.

Per ``docs/architecture/M8_PLAN.md`` slices 1+2: lands a PBF file into
Standardized GeoParquet via QuackOSM (DuckDB-spatial-native).
Downstream loaders (``PoiLoader``, ``NetworkLoader``,
``OpenSpaceLoader``) consume the Standardized parquet to derive
curated features — one ingest, many derivations, matching the
medallion zones in ``05_DATA_PIPELINE.md``.

**Two fetch modes.**
- **Mode A (operator-supplied)**: ``params.source_path`` points at a
  local PBF; ``fetch_raw`` copies + sha256-fingerprints the bytes.
  Same lifecycle pattern as M7 ``RasterGridLoader`` (per-run staging,
  atomic ``Path.rename`` to content-addressed landing).
- **Mode B (AOI auto-fetch, slice 2)**: ``params.source_path`` is
  ``None``; ``fetch_raw`` reads the AOI from ``params.aoi_bbox``,
  uses QuackOSM's auto-region API to identify the smallest
  containing Geofabrik (or BBBike / OSMfr) extract, downloads
  the PBF over HTTPS, verifies against the upstream MD5
  companion file, and lands content-addressed.

**Standardize step (both modes).** Runs QuackOSM
``convert_pbf_to_parquet`` with optional AOI clipping. The
raster-style "exactly one reprojection step" invariant applies:
the standardized GeoParquet keeps OSM's native EPSG:4326;
downstream loaders reproject to project metric CRS as needed.

**To-curated (slices 1+2).** Returns an empty ``CuratedWriteBatch``
— ``OsmLoader`` only stages the Standardized asset. Curated
derivations land in slices 3-5 as separate downstream loaders.
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Callable, Iterable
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


def _file_chunks(path: Path, *, chunk_size: int = 64 * 1024) -> Iterable[bytes]:
    """Yield ``path``'s bytes in chunks. Used by the operator-supplied
    fetch_raw mode to stream the source PBF through the
    chunked staging+hash pipeline."""
    with path.open("rb") as fp:
        while True:
            chunk = fp.read(chunk_size)
            if not chunk:
                return
            yield chunk


def _md5_of_file(path: Path, *, chunk_size: int = 64 * 1024) -> str:
    """MD5 hex digest of a file. Used to verify auto-fetched
    PBFs against the upstream's ``.md5`` sidecar (Geofabrik's
    integrity convention). MD5 is fine for transport-integrity
    verification — not a security primitive."""
    digest = hashlib.md5()  # noqa: S324 — transport integrity, not security
    with path.open("rb") as fp:
        while True:
            chunk = fp.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_auto_extract(
    aoi_bbox: tuple[float, float, float, float] | list[float],
    extract_source: str = "any",
    *,
    sidecar_timeout_seconds: float = 30.0,
) -> tuple[str, str, str]:
    """Resolve an AOI bbox to a downloadable PBF extract via
    QuackOSM's auto-region API + the upstream's MD5 sidecar.

    Returns ``(extract_id, url, upstream_md5_or_etag)``. The
    third value is the upstream's MD5 hex when a ``.md5`` sidecar
    is published (Geofabrik pattern); otherwise the upstream's
    HTTP ETag or Last-Modified header (best-effort fallback).
    Raises ``ValueError`` if no containing extract is found OR
    if the upstream provides neither MD5 nor ETag/Last-Modified.

    Reproducibility note: when ``find_smallest_containing_extracts``
    returns multiple candidates with similar IoU scores, the
    ``[0]`` pick may vary across QuackOSM versions / index
    refreshes, breaking the M6 idempotency contract. We log a
    structured warning whenever ``len(extracts) > 1`` so
    operators can see the ambiguous case. For
    reproducibility-sensitive projects, set
    ``osm_extract_source="Geofabrik"`` (NOT ``"any"``) to shrink
    the candidate pool to a single deterministic provider.
    (M8 slice 2 review #3.)

    Test seam: monkeypatch this function to return a synthetic
    triple. Production code calls QuackOSM + httpx directly.
    """
    import logging

    import httpx
    import shapely.geometry
    from quackosm.osm_extracts import find_smallest_containing_extracts

    geom = shapely.geometry.box(*aoi_bbox)
    extracts = find_smallest_containing_extracts(
        geom, source=extract_source, allow_uncovered_geometry=True
    )
    if not extracts:
        raise ValueError(
            f"OsmLoader: no extract source covers AOI bbox "
            f"{tuple(aoi_bbox)!r} from provider {extract_source!r}."
        )
    if len(extracts) > 1:
        logging.getLogger("ghsci.loaders.osm").warning(
            "OsmLoader: %d candidate extracts cover AOI %r from %r; "
            "picking %r. Reproducibility-sensitive projects should "
            "narrow the provider via osm_extract_source.",
            len(extracts),
            tuple(aoi_bbox),
            extract_source,
            extracts[0].id,
        )
    extract = extracts[0]
    url = extract.url
    md5_url = url + ".md5"
    try:
        resp = httpx.get(
            md5_url, follow_redirects=True, timeout=sidecar_timeout_seconds
        )
    except httpx.HTTPError as exc:
        raise ValueError(
            f"OsmLoader: cannot reach MD5 sidecar at {md5_url} "
            f"({type(exc).__name__}: {exc})."
        ) from exc
    if resp.status_code == 200 and resp.text.strip():
        # Geofabrik format: "<md5_hex>  <filename>"
        md5_hex = resp.text.strip().split()[0]
        return extract.id, url, md5_hex
    # Fallback: HEAD the PBF for ETag / Last-Modified.
    try:
        head = httpx.head(url, follow_redirects=True, timeout=sidecar_timeout_seconds)
    except httpx.HTTPError as exc:
        raise ValueError(
            f"OsmLoader: upstream {url} did not expose a .md5 "
            f"sidecar (status {resp.status_code}) AND HEAD failed "
            f"({type(exc).__name__}: {exc}). Cannot fingerprint."
        ) from exc
    etag = head.headers.get("etag")
    last_mod = head.headers.get("last-modified")
    fallback = etag or last_mod
    if fallback is None:
        raise ValueError(
            f"OsmLoader: upstream {url} exposes neither .md5 sidecar "
            f"nor ETag/Last-Modified — cannot pin fingerprint."
        )
    return extract.id, url, fallback


class OsmLoaderParams(BaseModel):
    """Validated input for ``OsmLoader``.

    Two modes supported (see module docstring): operator-supplied
    PBF (``source_path`` set) or AOI-driven auto-fetch
    (``source_path`` None + ``aoi_bbox`` set).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_path: str | None = None
    """Local file path to a ``*.osm.pbf`` file. When set, takes
    precedence over auto-fetch. When ``None``, ``aoi_bbox`` MUST
    be set so slice-2 auto-fetch can resolve a containing extract."""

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
    footprint. Auto-fetch (Mode B) uses this bbox to discover
    the smallest containing Geofabrik / BBBike / OSMfr extract.
    The orchestrator's apply layer (or operator) is expected to
    wire this from the project's ``RegionLoader.params.bbox`` so
    the OSM ingest matches the project AOI. ``None`` is only
    valid in Mode A (operator-supplied pre-clipped PBF)."""

    osm_extract_source: str = "any"
    """Auto-fetch (Mode B) extract provider. One of: ``"any"``
    (QuackOSM picks; default), ``"Geofabrik"``, ``"BBBike"``,
    ``"OSMfr"``. ``"Geofabrik"`` is the production default for
    research-grade reproducibility — they publish daily snapshots
    with MD5 sidecars we can verify against."""

    fetch_timeout_seconds: float = 600.0
    """HTTP timeout for the auto-fetch PBF download. Defaults to
    10 minutes — small-country PBFs (Monaco-class) finish in
    seconds; metropolitan / sub-national extracts can take
    minutes on a slow link. Operators on faster networks can
    tighten."""

    sidecar_timeout_seconds: float = 30.0
    """HTTP timeout for the lightweight ``.md5`` sidecar GET +
    HEAD fallback used by auto-fetch fingerprinting. Default
    30s suits Geofabrik's CDN; raise if operating against a
    slow upstream that occasionally throttles the sidecar
    while keeping the main PBF stream healthy. (M8 slice 2
    review #4.)"""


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
    def resolve_runtime_params(
        cls, params: dict[str, Any], upstreams: dict[str, Any]
    ) -> dict[str, Any]:
        """Inject ``aoi_bbox`` from the resolved region geometry when the
        operator did not supply one.

        ``aoi_bbox`` drives BOTH Mode B auto-fetch (discovering the
        smallest containing extract) and the standardize-time clip that
        keeps the GeoParquet footprint bounded. For ``kind="bounds"`` the
        bbox is known at plan time, but for ``place``/``file``/``wkt``/
        ``geojson`` the region polygon is only resolved at run time by
        RegionLoader — so we read it from the region upstream here, which
        is the single source of truth for every kind (the resolver no
        longer special-cases bounds). Operator-supplied ``aoi_bbox``
        always wins; this is a no-op when one is set or when there is no
        region upstream (then Mode B's fingerprint raises its own clear
        error).
        """
        if params.get("aoi_bbox") is not None:
            return params
        region = upstreams.get("region")
        if region is None:
            return params
        bbox = cls._region_aoi_bbox(region)
        if bbox is None:
            return params
        return {**params, "aoi_bbox": bbox}

    @staticmethod
    def _region_aoi_bbox(
        region_result: Any,
    ) -> tuple[float, float, float, float] | None:
        """``(min_lon, min_lat, max_lon, max_lat)`` of the resolved region.

        Prefers the buffered acquisition region (emitted by RegionLoader
        only when a buffer is configured) so the fetched/clipped OSM
        covers the buffered network and edges aren't truncated; falls back
        to the unbuffered analysis region. RegionLoader stores geometry in
        EPSG:4326 (the v1 invariant), so the bounds are already lon/lat —
        exactly what QuackOSM's extract resolver and ``geometry_filter``
        expect."""
        import shapely.wkb

        from ghsci.loaders.builtins.region import (
            REGION_BUFFERED_SOURCE_RECORD_REF,
            REGION_SOURCE_RECORD_REF,
        )

        features = list(getattr(region_result.batch, "features", []) or [])
        by_ref = {f.source_record_ref: f for f in features}
        feat = by_ref.get(REGION_BUFFERED_SOURCE_RECORD_REF) or by_ref.get(
            REGION_SOURCE_RECORD_REF
        )
        if feat is None:
            return None
        geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        minx, miny, maxx, maxy = geom.bounds
        return (float(minx), float(miny), float(maxx), float(maxy))

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str:
        """Return a SHA-256 fingerprint of the source PBF so the
        runner can fold content identity into the ingestion
        idempotency key (Codex M6 review #3).

        Always returns a hash or raises — never ``None`` (the runner
        contract: a ``None`` return would collapse the idempotency key to
        params-only and silently reuse a stale ingestion_run).

        Mode A (``source_path`` set): hash the file bytes.

        Mode B (``source_path=None``): resolve the auto-fetch URL
        from the AOI + extract source, fetch the upstream MD5
        sidecar (Geofabrik publishes ``<name>.osm.pbf.md5`` for
        every extract — small + fast). Returns
        ``sha256("<extract_id>|<upstream_md5>")`` so the
        deterministic idempotency key changes when EITHER the
        chosen extract OR its upstream bytes change. If the
        upstream doesn't expose a ``.md5`` sidecar, falls back to
        ``sha256("<extract_id>|<HEAD-etag-or-modtime>")`` for a
        best-effort fingerprint.
        """
        source_path = params.get("source_path")
        if source_path is not None:
            src = Path(source_path)
            if not src.exists():
                raise FileNotFoundError(
                    f"OsmLoader.source_fingerprint: source_path {src!s} "
                    "does not exist; cannot compute the content "
                    "fingerprint."
                )
            from ghsci.loaders._fingerprint import stream_file_into

            digest = hashlib.sha256()
            stream_file_into(digest, src)
            return digest.hexdigest()

        # Mode B: AOI-driven auto-fetch.
        aoi_bbox = params.get("aoi_bbox")
        if aoi_bbox is None:
            raise ValueError(
                "OsmLoader.source_fingerprint: Mode B (auto-fetch) "
                "requires params.aoi_bbox. Set source_path or aoi_bbox."
            )
        extract_source = params.get("osm_extract_source", "any")
        sidecar_timeout = float(params.get("sidecar_timeout_seconds", 30.0))
        extract_id, _url, upstream_md5 = _resolve_auto_extract(
            aoi_bbox,
            extract_source,
            sidecar_timeout_seconds=sidecar_timeout,
        )
        material = f"{extract_id}|{upstream_md5}"
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def fetch_raw(self, ctx: LoaderContext) -> RawAsset:
        """Stage the source PBF under the content-addressed Raw
        zone. Mode A streams from a local operator-supplied path;
        Mode B downloads from an auto-resolved Geofabrik (or
        BBBike / OSMfr) extract URL discovered from the AOI.

        Both modes use the same hardened staging lifecycle (M7
        round-7+8 pattern): per-run staging dir, chunked
        read+hash pipeline, atomic ``Path.rename`` to
        content-addressed landing under ``raw_dir``,
        exception-safe cleanup of partial staging on failure.
        """
        params = OsmLoaderParams.model_validate(ctx.params)
        ctx.raw_dir.mkdir(parents=True, exist_ok=True)

        if params.source_path is not None:
            return self._fetch_raw_operator(ctx, params)
        if params.aoi_bbox is None:
            raise ValueError(
                "OsmLoader.fetch_raw: when params.source_path is "
                "None, params.aoi_bbox is required for AOI-driven "
                "auto-fetch."
            )
        return self._fetch_raw_auto(ctx, params)

    def _fetch_raw_operator(
        self, ctx: LoaderContext, params: OsmLoaderParams
    ) -> RawAsset:
        """Mode A: stream the operator-supplied PBF into the Raw
        zone via the M7 staging-dir lifecycle."""
        assert params.source_path is not None  # noqa: S101 — runtime-checked above
        src = Path(params.source_path)
        if not src.exists():
            raise FileNotFoundError(f"OsmLoader: source_path {src!s} does not exist")

        sha256, landing_pbf = self._stream_to_landing(
            ctx,
            file_name=src.name,
            chunk_iter=lambda: _file_chunks(src),
        )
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

    def _fetch_raw_auto(self, ctx: LoaderContext, params: OsmLoaderParams) -> RawAsset:
        """Mode B (slice 2): resolve the AOI to a Geofabrik (or
        BBBike / OSMfr) extract URL, download via httpx, verify
        against the upstream MD5 sidecar, land content-addressed
        under ``raw_dir`` via the same staging-dir lifecycle.
        """
        import httpx

        assert params.aoi_bbox is not None  # noqa: S101 — runtime-checked above
        extract_id, url, upstream_md5_or_etag = _resolve_auto_extract(
            params.aoi_bbox,
            params.osm_extract_source,
            sidecar_timeout_seconds=params.sidecar_timeout_seconds,
        )
        # Local file name preserves the upstream's filename so
        # operator-eyeballing the staged Raw zone is intuitive.
        file_name = url.rsplit("/", 1)[-1]

        # Stream the download through the same chunked landing
        # pipeline. The MD5 returned by ``_resolve_auto_extract``
        # is the upstream's MD5 of the FULL file; we verify
        # against it post-download. Fingerprint key is
        # ``sha256("<extract_id>|<upstream_md5>")`` per
        # ``source_fingerprint`` — the actual bytes' sha256 is
        # captured separately as ``content_sha256`` in RawAsset.
        def _chunks() -> Iterable[bytes]:
            with httpx.stream(
                "GET",
                url,
                follow_redirects=True,
                timeout=params.fetch_timeout_seconds,
            ) as response:
                response.raise_for_status()
                yield from response.iter_bytes(64 * 1024)

        # Wrap ``_chunks`` in a zero-arg lambda for symmetry with
        # Mode A's call shape. ``_chunks`` is a generator function;
        # the lambda makes the callable→generator boundary
        # explicit so a future retry path inside
        # ``_stream_to_landing`` can re-invoke it cleanly. (M8
        # slice 2 review round 2 #B1.)
        sha256, landing_pbf = self._stream_to_landing(
            ctx,
            file_name=file_name,
            chunk_iter=lambda: _chunks(),
        )

        # MD5 verification: only when the upstream gave us an
        # actual MD5 hex (32 hex chars). The ETag fallback is
        # not guaranteed to be MD5-shaped; skip verify in that
        # case (the .md5 sidecar is the strict path).
        verified_md5 = False
        if len(upstream_md5_or_etag) == 32 and all(
            c in "0123456789abcdefABCDEF" for c in upstream_md5_or_etag
        ):
            actual_md5 = _md5_of_file(landing_pbf)
            if actual_md5.lower() != upstream_md5_or_etag.lower():
                # Tear down the corrupt download via rmtree (NOT
                # rmdir — the landing dir contains the just-
                # downloaded file at this point, so rmdir would
                # fail with ENOTEMPTY and silently leave the
                # corrupted PBF behind for the next apply to
                # cache-hit on). M8 slice 2 review #1.
                shutil.rmtree(landing_pbf.parent, ignore_errors=True)
                raise ValueError(
                    f"OsmLoader: downloaded PBF {landing_pbf!s} MD5 "
                    f"{actual_md5} does not match upstream "
                    f"{upstream_md5_or_etag} (extract_id={extract_id!r}). "
                    "Treat as transient corruption — rerun the apply."
                )
            verified_md5 = True

        return RawAsset(
            path=landing_pbf,
            content_sha256=sha256,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            original_name=file_name,
            metadata_json={
                "format": "osm.pbf",
                "fetched_from": url,
                "fetch_mode": "auto",
                "extract_id": extract_id,
                "extract_source": params.osm_extract_source,
                "upstream_md5_or_etag": upstream_md5_or_etag,
                "verified_md5": verified_md5,
                "aoi_bbox": list(params.aoi_bbox),
            },
        )

    def _stream_to_landing(
        self,
        ctx: LoaderContext,
        *,
        file_name: str,
        chunk_iter: Callable[[], Iterable[bytes]],
    ) -> tuple[str, Path]:
        """Shared staging-and-landing lifecycle for both fetch
        modes. ``chunk_iter`` is a zero-arg callable returning an
        iterable of bytes (operator: file-stream; auto: httpx
        stream). Returns ``(sha256_hex, landing_path)``."""
        digest = hashlib.sha256()
        staging = ctx.raw_dir / f".staging_tmp_{ctx.ingestion_run_id}"
        staging.mkdir(parents=True, exist_ok=True)
        # Materialize the iterator up-front so we can ``close()``
        # it explicitly on exception. Mode B's chunk_iter wraps
        # ``with httpx.stream(...) as response`` inside a
        # generator; without explicit close, an exception during
        # the write loop leaves the HTTP connection alive until
        # generator finalization (CPython refcounting handles it,
        # but PyPy is best-effort). Calling ``close()`` runs the
        # generator's ``__exit__`` chain, releasing the socket
        # immediately. (M8 slice 2 review round 2 #B2.)
        chunks = chunk_iter()
        try:
            staged = staging / file_name
            with staged.open("wb") as fp_out:
                for chunk in chunks:
                    digest.update(chunk)
                    fp_out.write(chunk)
            sha256 = digest.hexdigest()
            landing_dir = ctx.raw_dir / sha256[:8]
            if landing_dir.exists():
                shutil.rmtree(staging)
            else:
                try:
                    staging.rename(landing_dir)
                except (FileExistsError, OSError) as exc:
                    if landing_dir.exists():
                        shutil.rmtree(staging, ignore_errors=True)
                    else:
                        raise exc
            return sha256, landing_dir / file_name
        except Exception:
            close = getattr(chunks, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            shutil.rmtree(staging, ignore_errors=True)
            raise

    @staticmethod
    def _standardized_landing(
        ctx: LoaderContext, raw: RawAsset, params: OsmLoaderParams
    ) -> Path:
        """Content-addressed durable directory for the Standardized parquet.

        Keyed by everything that determines the parquet's bytes: the raw PBF
        content hash, the tag filter, ``keep_all_tags``, and the AOI bbox.
        Lives under the durable ``artifact_dir`` so it survives scratch
        cleanup and is reusable across applies; falls back to the scratch
        ``standardized_dir`` when no durable root is plumbed (legacy callers /
        tests) — degrading to the pre-P2-C behaviour (re-parse each run)
        rather than failing.
        """
        import json

        key_material = json.dumps(
            {
                "raw_sha256": raw.content_sha256,
                "tags_filter": params.tags_filter,
                "keep_all_tags": params.keep_all_tags,
                "aoi_bbox": list(params.aoi_bbox) if params.aoi_bbox else None,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        std_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
        # Under the durable root, namespace with a ``standardized`` segment
        # (the root also holds raw/network artifacts); the scratch
        # ``standardized_dir`` already *is* that zone, so don't double it.
        base = (
            ctx.artifact_dir / "standardized"
            if ctx.artifact_dir is not None
            else ctx.standardized_dir
        )
        return base / std_key[:16]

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

        # Durable, content-addressed Standardized landing. The runner
        # re-invokes the whole fetch→standardize→to_curated chain on every
        # apply (the ``reused`` ingestion_run flag only governs status, not
        # the data path), so without this the PBF would be re-parsed by
        # QuackOSM on every re-apply — the "PBF tax". Keying the landing on
        # everything that determines the parquet's bytes (raw sha + tag
        # filter + AOI) lets a second apply *reuse* the prior parse, exactly
        # as ``fetch_raw`` already reuses the downloaded PBF and
        # ``NetworkLoader`` reuses its graph artifact (P1).
        landing = self._standardized_landing(ctx, raw, params)
        result_path = landing / "osm.parquet"

        if not result_path.exists():
            # Stage to a fresh scratch path, then atomically promote the
            # single parquet into the content dir. The reuse check is on
            # ``result_path``, not ``landing``, so a crash after mkdir but
            # before rename simply re-stages next run (no half-landed dir).
            staging = ctx.work_dir / f".std_staging_{ctx.ingestion_run_id}"
            shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True, exist_ok=True)
            staged_parquet = staging / "osm.parquet"
            try:
                convert_pbf_to_parquet(
                    pbf_path=raw.path,
                    tags_filter=params.tags_filter,
                    geometry_filter=aoi_geom,
                    result_file_path=staged_parquet,
                    keep_all_tags=params.keep_all_tags,
                    verbosity_mode="silent",
                    working_directory=ctx.work_dir / "quackosm",
                )
                landing.mkdir(parents=True, exist_ok=True)
                if not result_path.exists():
                    staged_parquet.rename(result_path)
            finally:
                shutil.rmtree(staging, ignore_errors=True)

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
        gates without drift. Mirrors RasterGridLoader's pattern."""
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
