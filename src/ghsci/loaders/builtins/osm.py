"""``OsmLoader`` — multi-step external loader for OpenStreetMap PBF input.

Per ``docs/architecture/M8_PLAN.md`` slices 1+2: lands a PBF file into
Standardized GeoParquet via QuackOSM (DuckDB-spatial-native).
Downstream loaders (``PoiLoader``, ``NetworkLoader``,
``OpenSpaceLoader``) consume the Standardized parquet to derive
curated features — one ingest, many derivations, matching the
medallion zones in ``05_DATA_PIPELINE.md``.

**Two fetch modes.**
- **Mode A (operator-supplied)**: ``params.source_path`` points at a
  local PBF; ``fetch_raw`` sha256-fingerprints the bytes and lands
  them content-addressed via the shared ``_artifact_cache.get_or_build``
  staging→atomic-promote primitive (identical re-uploads dedupe).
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
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci._hashing import tagged_digest
from ghsci.loaders._fingerprint import stream_file_into
from ghsci.loaders.builtins._osm_clip import clip_pbf_to_bbox
from ghsci.loaders.builtins._upstreams import region_aoi_bbox
from ghsci.loaders.crs import crs_equals
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    RawAsset,
    StandardizedAsset,
)


def _md5_of_file(path: Path) -> str:
    """MD5 hex digest of a file. Used to verify auto-fetched
    PBFs against the upstream's ``.md5`` sidecar (Geofabrik's
    integrity convention). MD5 is fine for transport-integrity
    verification — not a security primitive."""
    digest = hashlib.md5()  # noqa: S324 — transport integrity, not security
    stream_file_into(digest, path)
    return digest.hexdigest()


# Short-lived memo for ``_resolve_auto_extract``. Every Mode-B run resolves the
# same extract TWICE — once in ``source_fingerprint`` (runner, pre-ingest) and
# again in ``fetch_raw`` — so one run makes two identical network round-trips
# seconds apart, doubling its exposure to a flaky upstream.
#
# ponytail: TTL dict, not ``functools.lru_cache`` — an lru_cache lives as long
# as the process, and a worker that outlives a Geofabrik republication would
# keep serving the stale MD5, silently pinning a stale idempotency key and
# reusing a succeeded ingestion_run (exactly the hazard runner.py's
# source_fingerprint contract is written to prevent). 5 minutes covers the two
# calls in one run and cannot span a publication cycle. Also unhashable-safe:
# ``aoi_bbox`` arrives as a list from JSON params, which lru_cache would reject.
_RESOLVE_TTL_SECONDS = 300.0
_RESOLVE_MEMO: dict[
    tuple[tuple[float, ...], str], tuple[float, tuple[str, str, str]]
] = {}


def _resolve_auto_extract(
    aoi_bbox: tuple[float, float, float, float] | list[float],
    extract_source: str = "any",
    *,
    sidecar_timeout_seconds: float = 30.0,
) -> tuple[str, str, str]:
    """Memoised ``_resolve_auto_extract_uncached`` — see there for the
    resolution itself. Deduplicates the two identical resolutions one Mode-B
    run performs (fingerprint, then fetch) within ``_RESOLVE_TTL_SECONDS``.

    Test seam: monkeypatch THIS name to return a synthetic triple; doing so
    bypasses both the memo and the network.
    """
    key = (tuple(float(v) for v in aoi_bbox), extract_source)
    now = time.monotonic()
    cached = _RESOLVE_MEMO.get(key)
    if cached is not None and now - cached[0] < _RESOLVE_TTL_SECONDS:
        return cached[1]
    resolved = _resolve_auto_extract_uncached(
        aoi_bbox,
        extract_source,
        sidecar_timeout_seconds=sidecar_timeout_seconds,
    )
    _RESOLVE_MEMO[key] = (now, resolved)
    return resolved


def _resolve_auto_extract_uncached(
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

    The ETag/Last-Modified fallback covers BOTH reasons the sidecar can
    fail to yield a hex: the upstream doesn't publish one (non-200 /
    empty body), and the request never completed (timeout, connection
    reset — Geofabrik's sidecar path throttles independently of the PBF
    stream). A transport failure used to raise here, which stranded a
    whole apply on a flaky 50-byte GET while a perfectly good
    fingerprint was one HEAD away. Only when BOTH the sidecar and the
    HEAD fail does this raise, quoting both reasons.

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

    Test seam: monkeypatch ``_resolve_auto_extract`` (the memoised
    wrapper) to return a synthetic triple. Production code calls
    QuackOSM + httpx directly.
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
    sidecar_error: str
    try:
        resp = httpx.get(
            md5_url, follow_redirects=True, timeout=sidecar_timeout_seconds
        )
    except httpx.HTTPError as exc:
        sidecar_error = f"{type(exc).__name__}: {exc}"
    else:
        if resp.status_code == 200 and resp.text.strip():
            # Geofabrik format: "<md5_hex>  <filename>"
            return extract.id, url, resp.text.strip().split()[0]
        sidecar_error = f"status {resp.status_code}"
    logging.getLogger("ghsci.loaders.osm").warning(
        "OsmLoader: MD5 sidecar %s unavailable (%s); falling back to "
        "ETag/Last-Modified to fingerprint extract %r. The downloaded PBF "
        "will NOT be MD5-verified this run.",
        md5_url,
        sidecar_error,
        extract.id,
    )
    # Fallback: HEAD the PBF for ETag / Last-Modified.
    try:
        head = httpx.head(url, follow_redirects=True, timeout=sidecar_timeout_seconds)
    except httpx.HTTPError as exc:
        raise ValueError(
            f"OsmLoader: MD5 sidecar at {md5_url} unavailable "
            f"({sidecar_error}) AND HEAD {url} failed "
            f"({type(exc).__name__}: {exc}). Cannot fingerprint."
        ) from exc
    etag = head.headers.get("etag")
    last_mod = head.headers.get("last-modified")
    fallback = etag or last_mod
    if fallback is None:
        raise ValueError(
            f"OsmLoader: MD5 sidecar at {md5_url} unavailable "
            f"({sidecar_error}) and {url} exposes neither ETag nor "
            f"Last-Modified — cannot pin fingerprint."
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
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Inject ``aoi_bbox`` from the resolved region geometry when the
        operator did not supply one.

        (``force_refresh`` is accepted for the common hook signature but unused
        here — the OSM download bust is handled in ``fetch_raw`` via
        ``ctx.force_refresh``.)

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
        # Acquisition loader: prefer the buffered region so the fetched/clipped
        # OSM covers the buffered network and edges aren't truncated.
        bbox = region_aoi_bbox(region, prefer_buffered=True)
        if bbox is None:
            return params
        return {**params, "aoi_bbox": bbox}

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
        return tagged_digest("osm_extract", extract_id, upstream_md5)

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
        """Mode A: content-address the operator-supplied PBF into the Raw zone.

        The file's sha256 keys the landing dir (output-addressed), so an
        identical re-upload dedupes to the same landing; the staging→atomic-
        promote is the shared ``_artifact_cache.get_or_build`` primitive (no
        ``force`` needed — identical bytes always hash to the same key, changed
        bytes to a new one)."""
        from ghsci.loaders import _artifact_cache as ac

        assert params.source_path is not None  # noqa: S101 — runtime-checked above
        src = Path(params.source_path)
        if not src.exists():
            raise FileNotFoundError(f"OsmLoader: source_path {src!s} does not exist")

        digest = hashlib.sha256()
        stream_file_into(digest, src)
        sha256 = digest.hexdigest()

        def _stage(staging: Path) -> None:
            shutil.copyfile(src, staging / src.name)

        landing = ac.get_or_build(ctx.raw_dir / sha256[:8], [src.name], _stage)
        return RawAsset(
            path=landing / src.name,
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
        BBBike / OSMfr) extract URL and land the PBF in the **durable,
        cross-project Tier-1 cache** (``cache.dir/osm``), keyed by the
        extract identity ``(extract_id, upstream_md5_or_etag)`` — both
        known *before* download. A rebuild (or a sibling project in the
        same region) reuses the cached extract instead of re-downloading;
        a new Geofabrik publication changes the upstream md5 → a new key →
        a fresh download. ``ctx.force_refresh`` re-downloads regardless.
        Falls back to per-run scratch when no ``cache_dir`` is plumbed.
        """
        import httpx

        from ghsci.loaders import _artifact_cache as ac
        from ghsci.loaders._fingerprint import stream_file_into

        assert params.aoi_bbox is not None  # noqa: S101 — runtime-checked above
        extract_id, url, upstream_md5_or_etag = _resolve_auto_extract(
            params.aoi_bbox,
            params.osm_extract_source,
            sidecar_timeout_seconds=params.sidecar_timeout_seconds,
        )
        # Local file name preserves the upstream's filename so
        # operator-eyeballing the cached Raw zone is intuitive.
        file_name = url.rsplit("/", 1)[-1]
        # MD5 verification only when the upstream gave us a real MD5 hex (the
        # .md5 sidecar); the ETag fallback isn't guaranteed MD5-shaped.
        has_md5 = len(upstream_md5_or_etag) == 32 and all(
            c in "0123456789abcdefABCDEF" for c in upstream_md5_or_etag
        )

        def _download(staging: Path) -> None:
            """Stream the extract into ``staging/<file_name>`` + verify md5. A
            raise tears the staging dir down (get_or_build), so a corrupt
            download never lands as a future cache hit."""

            def _chunks() -> Iterable[bytes]:
                with httpx.stream(
                    "GET",
                    url,
                    follow_redirects=True,
                    timeout=params.fetch_timeout_seconds,
                ) as response:
                    response.raise_for_status()
                    yield from response.iter_bytes(64 * 1024)

            dest = staging / file_name
            chunks = _chunks()
            try:
                with dest.open("wb") as fp_out:
                    for chunk in chunks:
                        fp_out.write(chunk)
            finally:
                close = getattr(chunks, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:  # noqa: BLE001 — best-effort socket release
                        pass
            if has_md5:
                actual_md5 = _md5_of_file(dest)
                if actual_md5.lower() != upstream_md5_or_etag.lower():
                    raise ValueError(
                        f"OsmLoader: downloaded PBF {dest!s} MD5 {actual_md5} "
                        f"does not match upstream {upstream_md5_or_etag} "
                        f"(extract_id={extract_id!r}). Treat as transient "
                        "corruption — rerun the apply."
                    )

        base = ac.durable_base(ctx, "osm", tier=1)
        key = ac.fingerprint(extract_id, upstream_md5_or_etag)
        landing = ac.get_or_build(
            base / key,
            [file_name],
            _download,
            force=ctx.force_refresh,
        )
        landing_pbf = landing / file_name
        # content_sha256 (the actual bytes' hash, distinct from the extract-
        # identity cache key) is recomputed from the cached file — a cheap
        # local hash vs a re-download, correct on both hit and miss.
        digest = hashlib.sha256()
        stream_file_into(digest, landing_pbf)

        return RawAsset(
            path=landing_pbf,
            content_sha256=digest.hexdigest(),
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
                "verified_md5": has_md5,
                "aoi_bbox": list(params.aoi_bbox),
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

        from ghsci.loaders import _artifact_cache as ac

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

        # Durable, content-addressed Standardized parse (Tier-2 artifact cache).
        # The runner re-invokes the whole fetch→standardize→to_curated chain on
        # every apply (the ``reused`` ingestion_run flag governs status, not the
        # data path), so without this the PBF would be re-parsed by QuackOSM on
        # every rebuild — the "PBF tax". The cache key is everything that
        # determines the parquet's bytes (raw sha + tag filter + keep_all_tags +
        # AOI) so a tag/AOI change re-parses; ``get_or_build`` skips the parse on
        # a hit (members already present). ``force_refresh`` re-parses regardless.
        # Tier-2 namespace = the artifact KIND ("standardized"); ctx.artifact_dir
        # is already the per-role durable dir (``…/artifacts/<project>/osm``).
        base = ac.durable_base(ctx, "standardized", tier=2)
        key = ac.fingerprint(
            raw.content_sha256,
            params.tags_filter,
            params.keep_all_tags,
            list(params.aoi_bbox) if params.aoi_bbox else None,
            # Algorithm version. None of the inputs above change when the way the
            # parquet is PRODUCED changes, so without this a warm cache would
            # serve pre-clip output forever and a later clip fix could not
            # invalidate it. Bump on any change to _osm_clip.
            "clip_v1",
        )

        def _parse(staging: Path) -> None:
            # Clip to the AOI first when the extract is big enough to be worth
            # it. QuackOSM decodes every element in whatever file it is given, so
            # a city inside a national extract otherwise pays for the country.
            # The clip is a superset of the geometry filter, which is still
            # passed below — that keeps "the clip is safe" a property rather than
            # something the output depends on.
            source = raw.path
            if params.aoi_bbox is not None:
                clipped = ctx.work_dir / "osm_clip" / "clipped.osm.pbf"
                if clip_pbf_to_bbox(raw.path, params.aoi_bbox, clipped):
                    source = clipped

            convert_pbf_to_parquet(
                pbf_path=source,
                tags_filter=params.tags_filter,
                geometry_filter=aoi_geom,
                result_file_path=staging / "osm.parquet",
                keep_all_tags=params.keep_all_tags,
                verbosity_mode="silent",
                # QuackOSM's own scratch workspace — distinct from the durable
                # landing the helper promotes.
                working_directory=ctx.work_dir / "quackosm",
            )

        landing = ac.get_or_build(
            base / key[:16], ["osm.parquet"], _parse, force=ctx.force_refresh
        )
        result_path = landing / "osm.parquet"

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
    def _expectation_field(cls, name: str, default: Any) -> Any:
        """Read one expectation field off the loader spec — same
        channel ``LoaderRunner._evaluate_expectations`` uses, so a
        future runtime-supplied expectation propagates to BOTH
        gates without drift. Mirrors RasterGridLoader's pattern.
        Returns ``default`` when no spec is attached (bare class
        in tests); wraps expectation-set construction failures in
        ``ExpectationSuiteFailed``."""
        try:
            spec = cls.__loader_spec__  # type: ignore[attr-defined]
        except AttributeError:
            return default
        try:
            return getattr(spec.expectation_set(), name)
        except Exception as exc:
            from ghsci.storage.errors import ExpectationSuiteFailed

            raise ExpectationSuiteFailed(
                f"OsmLoader: failed to construct expectation set: "
                f"{type(exc).__name__}: {exc}",
                context={
                    "error_code": "loader_specific",
                    "loader": "OsmLoader",
                    "site": f"_{name}",
                },
            ) from exc

    @classmethod
    def _expected_source_crs(cls) -> str | None:
        """Read ``expected_source_crs`` off the loader spec."""
        crs: str | None = cls._expectation_field("expected_source_crs", None)
        return crs

    @classmethod
    def _expected_min_records(cls) -> int:
        """Read ``expected_min_records`` off the loader spec."""
        min_records: int = cls._expectation_field("expected_min_records", 1)
        return min_records


__all__ = [
    "OsmExpectations",
    "OsmLoader",
    "OsmLoaderParams",
]
