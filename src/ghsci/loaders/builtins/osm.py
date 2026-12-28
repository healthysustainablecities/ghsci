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
  uses osmfinder to identify the smallest
  containing Geofabrik (or BBBike / OSMfr) extract, downloads
  the PBF over HTTPS, verifies against the upstream MD5
  companion file, and lands content-addressed.

**Standardize step (both modes).** Publishes one durable, typed,
consumer-complete AOI PBF for large inputs, then runs QuackOSM
``convert_pbf_to_parquet`` from that prepared source. The
raster-style "exactly one reprojection step" invariant applies:
the standardized GeoParquet keeps OSM's native EPSG:4326;
downstream loaders reproject to project metric CRS as needed.

**To-curated (slices 1+2).** Returns an empty ``CuratedWriteBatch``
— ``OsmLoader`` only stages the Standardized asset. Curated
derivations land in slices 3-5 as separate downstream loaders.
"""

from __future__ import annotations

import hashlib
import logging
import math
import multiprocessing
import shutil
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ghsci._abort import raise_if_aborted
from ghsci._hashing import sha256_file, tagged_digest
from ghsci.cache.sources import source_catalog_for
from ghsci.domain import SourceUpdateMode
from ghsci.loaders._download import content_length, report_download_progress
from ghsci.loaders._fingerprint import stream_file_into
from ghsci.loaders.builtins import _osm_clip
from ghsci.loaders.builtins._osm_clip import clip_pbf_to_bbox
from ghsci.loaders.builtins._upstreams import region_aoi_bbox
from ghsci.loaders.builtins.osm_assets import (
    PREPARED_OSM_EXTRACTOR_VERSION,
    PREPARED_OSM_MANIFEST_NAME,
    PREPARED_OSM_METADATA_KEY,
    PREPARED_OSM_PBF_NAME,
    PreparedOsmAsset,
    PreparedOsmManifest,
    PreparedOsmStrategy,
    validate_prepared_osm_asset,
)
from ghsci.loaders.builtins.osm_network_extract import (
    NetworkExtractionError,
    PbfMetadata,
    read_pbf_metadata,
)
from ghsci.loaders.crs import crs_equals
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.pins import SourcePinUnavailable, dataset_name
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    RawAsset,
    ResolvedSource,
    StandardizedAsset,
)
from ghsci.performance import current_task_performance, task_performance_phase
from ghsci.retrying import RetryPolicy, retry_transient
from ghsci.storage.interfaces.cache_catalog import ProjectSourcePin


class OsmUpstreamValidator(BaseModel):
    """Typed HTTP provenance; an opaque ETag is never inferred to be an MD5."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["md5", "etag", "last_modified"]
    value: str


class OsmExtractResolution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    extract_id: str
    url: str
    validator: OsmUpstreamValidator
    # (min_lon, min_lat, max_lon, max_lat) of the extract's index geometry.
    # Persisted with the source pin so reuse can cheaply re-check that the
    # pinned extract still covers the AOI it is being reused for — a pin that
    # cannot cover its consumer is a permanent failure loop, not a cache hit.
    # None only on legacy records resolved before this field existed.
    extract_bounds: tuple[float, float, float, float] | None = None


#: Same jittered-exponential shape the old inline loop had:
#: uniform(0, min(2^(n-1), 10)) between attempts, via ghsci.retrying.
_OSM_DOWNLOAD_RETRY_POLICY = RetryPolicy(
    max_attempts=4,
    initial_delay_seconds=1.0,
    backoff_multiplier=2.0,
    maximum_delay_seconds=10.0,
    jitter=True,
)


#: The panel's name for this source in ``SourcePinUnavailable``.
_OSM_DATASET = dataset_name("osm", "")


class _TransientOsmDownloadError(RuntimeError):
    """Retryable transport/server failure while streaming an OSM extract."""


def _md5_of_file(path: Path) -> str:
    """MD5 hex digest of a file. Used to verify auto-fetched
    PBFs against the upstream's ``.md5`` sidecar (Geofabrik's
    integrity convention). MD5 is fine for transport-integrity
    verification — not a security primitive."""
    digest = hashlib.md5()  # noqa: S324 — transport integrity, not security
    stream_file_into(digest, path)
    return digest.hexdigest()


def _optional_pbf_metadata(path: Path) -> PbfMetadata | None:
    """Read source lineage when present without rejecting headerless fixtures."""
    try:
        return read_pbf_metadata(path)
    except NetworkExtractionError as exc:
        if exc.error_code != "osm_source_coverage_unknown":
            raise
        return None


def _extract_file_name(resolved: Any) -> str:
    """The cached extract's file name: the upstream's own, so the Raw zone
    reads the way the provider's index does."""
    return str(resolved.source_uri).rsplit("/", 1)[-1]


def _extract_cache_key(resolved: Any) -> str:
    """The Tier-1 key of a resolved extract: its identity, known before download."""
    from ghsci.loaders import _artifact_cache as ac

    return ac.fingerprint(
        str(resolved.metadata["extract_id"]),
        resolved.validator_kind,
        resolved.validator_value,
    )


def _cached_osm_extract(
    resolved: Any,
    *,
    base_dir: Path,
    cache_enabled: bool,
    cache_catalog_path: Path | None,
) -> Any:
    """The resolved extract's verified Tier-1 artifact, or ``None`` when it is
    not cached. Never downloads."""
    from ghsci.loaders import _artifact_cache as ac

    key = _extract_cache_key(resolved)
    return ac.lookup_cached_at(
        cache_enabled=cache_enabled,
        cache_catalog_path=cache_catalog_path,
        landing_dir=base_dir / key,
        artifact_key=key,
    )


def _land_osm_extract(
    resolved: Any,
    *,
    fetch_timeout_seconds: float,
    base_dir: Path,
    cache_enabled: bool,
    cache_catalog_path: Path | None,
    force: bool = False,
    sidecar_timeout_seconds: float = 30.0,
) -> tuple[Any, str]:
    """Land the resolved OSM extract in the Tier-1 cache; return
    ``(CacheBuildResult, file_name)``.

    The single landing path shared by the loader's ``fetch_raw`` and the
    orchestrator's source-prefetch stage — one cache key discipline, so a
    prefetch and a loader fetch of the same extract are the same artifact.
    When the SQLite artifact catalog is bound, its lease gives cross-caller
    single-flight: whichever arrives second waits for the first download
    instead of re-issuing it.

    A source pinned to its bytes (``resolved.content_sha256``) accepts only
    those bytes: whatever else the URL serves is refused before it lands.
    """
    import httpx

    from ghsci.loaders import _artifact_cache as ac

    extract_id = str(resolved.metadata["extract_id"])
    url = resolved.source_uri
    validator_value = resolved.validator_value
    validator_kind = resolved.validator_kind
    pinned_sha256 = resolved.content_sha256
    if not validator_value or validator_kind not in {
        "md5",
        "etag",
        "last_modified",
    }:
        # Only a pin from before 0013 whose resolver row had moved on is
        # without one (``backfill_osm_pins``): its bytes are known, not where
        # to fetch them, and the clip cut from them is gone too.
        raise SourcePinUnavailable(
            _OSM_DATASET,
            f"the extract this project was prepared from ({extract_id!r}) is no "
            "longer kept, nor its clip; check for updates to select the current one",
        )
    file_name = _extract_file_name(resolved)
    has_md5 = validator_kind == "md5"

    def _download(staging: Path) -> None:
        """Stream the extract into ``staging/<file_name>`` + verify md5. A
        raise tears the staging dir down (get_or_build), so a corrupt
        download never lands as a future cache hit."""

        dest = staging / file_name
        can_resume = validator_kind in {"etag", "last_modified"}

        def _attempt() -> None:
            # Re-derived per attempt: a partial file left by the previous
            # attempt is exactly what Range/If-Range resumes from.
            offset = dest.stat().st_size if can_resume and dest.exists() else 0
            headers: dict[str, str] = {}
            if offset:
                headers = {
                    "Range": f"bytes={offset}-",
                    "If-Range": validator_value,
                }
            elif dest.exists():
                dest.unlink()
            with httpx.stream(
                "GET",
                url,
                headers=headers,
                follow_redirects=True,
                timeout=fetch_timeout_seconds,
            ) as response:
                status_code = int(getattr(response, "status_code", 200))
                if status_code in {408, 425, 429} or status_code >= 500:
                    raise _TransientOsmDownloadError(
                        f"upstream returned HTTP {status_code}"
                    )
                response.raise_for_status()
                response_headers = getattr(response, "headers", {})
                resumed = bool(
                    offset
                    and status_code == 206
                    and str(response_headers.get("content-range", "")).startswith(
                        f"bytes {offset}-"
                    )
                )
                # A server may ignore Range and return 200. That is a
                # valid full response, but appending it would corrupt the
                # PBF, so restart the file in-place.
                mode = "ab" if resumed else "wb"
                # A resumed body declares only what is left to send.
                done = offset if resumed else 0
                remaining = content_length(response)
                total = None if remaining is None else done + remaining
                with dest.open(mode) as output:
                    for chunk in response.iter_bytes(1024 * 1024):
                        # Same as download_to_file: Cancel lands within a
                        # chunk, not after the whole extract.
                        raise_if_aborted()
                        output.write(chunk)
                        done += len(chunk)
                        report_download_progress(done, total)

        log = logging.getLogger("ghsci.loaders.osm")
        retry_transient(
            _attempt,
            policy=_OSM_DOWNLOAD_RETRY_POLICY,
            retry_on=(httpx.TransportError, _TransientOsmDownloadError),
            on_retry=lambda attempt, exc, delay: log.warning(
                "OSM download attempt %d/%d failed; retrying in %.2fs: %s",
                attempt,
                _OSM_DOWNLOAD_RETRY_POLICY.max_attempts,
                delay,
                exc,
            ),
            # Call-time lookup so tests that monkeypatch ``time.sleep`` still
            # neutralize the waits (the helper's default binds at import).
            sleep=time.sleep,
        )
        if has_md5:
            actual_md5 = _md5_of_file(dest).lower()
            if actual_md5 != validator_value.lower():
                # Two failures end here. The provider may have replaced the
                # file since the source was pinned to its MD5, and the sidecar
                # then names what arrived; or the bytes were damaged on the way.
                current_md5 = _current_upstream_md5(
                    url, timeout_seconds=sidecar_timeout_seconds
                )
                if current_md5 == actual_md5:
                    raise SourcePinUnavailable(
                        _OSM_DATASET,
                        f"{url} now serves a newer extract (MD5 "
                        f"{actual_md5}) than the one this source is pinned to "
                        f"(MD5 {validator_value}, extract_id={extract_id!r}), and "
                        "the pinned one is no longer cached. Check for source "
                        "updates to prepare the project from the newer extract; "
                        "its results will change.",
                    )
                raise ValueError(
                    f"OsmLoader: downloaded PBF {dest!s} MD5 {actual_md5} "
                    f"does not match upstream {validator_value} "
                    f"(extract_id={extract_id!r}): the download was damaged "
                    "in transit. Rerun the apply."
                )
        if pinned_sha256 is not None and sha256_file(dest) != pinned_sha256:
            # The validator matched and the bytes did not: an ETag or
            # Last-Modified that outlived its file. Refused before it lands,
            # where it would stand in for the pinned bytes under their key.
            raise SourcePinUnavailable(
                _OSM_DATASET,
                f"{url} served other bytes than the extract this "
                f"source is pinned to (SHA-256 {pinned_sha256}, "
                f"extract_id={extract_id!r}), and the pinned one is no longer "
                "cached. Check for source updates to prepare the project from "
                "the newer extract; its results will change.",
            )

    def _timed_download(staging: Path) -> None:
        """Attribute transfer seconds/bytes to the bound task recorder;
        only runs on a cache miss, so a warm apply records no fetch_raw.
        Unbound (the prefetch thread) records nothing here — the prefetch
        stage logs its own duration."""
        recorder = current_task_performance()
        started = time.perf_counter()
        try:
            _download(staging)
        finally:
            if recorder is not None:
                recorder.add_phase("fetch_raw", time.perf_counter() - started)
        if recorder is not None and (staging / file_name).exists():
            recorder.increment("bytes_downloaded", (staging / file_name).stat().st_size)

    key = _extract_cache_key(resolved)
    cached = ac.get_or_build_cached_at(
        cache_enabled=cache_enabled,
        cache_catalog_path=cache_catalog_path,
        landing_dir=base_dir / key,
        members=[file_name],
        build=_timed_download,
        artifact_key=key,
        artifact_kind="osm_source_pbf",
        producer="ghsci.loaders.osm",
        producer_version="1",
        input_manifest={
            "extract_id": extract_id,
            "source_uri": url,
            "upstream_validator_kind": validator_kind,
            "upstream_validator": validator_value,
        },
        force=force,
    )
    return cached, file_name


def _prepared_osm_key(
    raw_content_sha256: str, aoi_bbox: tuple[float, float, float, float]
) -> str:
    """The clipped PBF's cache key: the raw bytes it is cut from, the cut, and
    the contract it is cut to."""
    from ghsci.loaders import _artifact_cache as ac

    return ac.fingerprint(
        raw_content_sha256,
        list(aoi_bbox),
        PREPARED_OSM_EXTRACTOR_VERSION,
        _osm_clip.BACKWARD_RELATION_DEPTH,
        _osm_clip.MIN_CLIP_BYTES,
    )


def _cached_prepared_osm_asset(
    ctx: LoaderContext,
    *,
    raw_content_sha256: str,
    aoi_bbox: tuple[float, float, float, float] | None,
    verify_content: bool = False,
) -> PreparedOsmAsset | None:
    """The clipped PBF already cut from ``raw_content_sha256``, found without
    the raw bytes; ``None`` when there is none to trust.

    What stands in for a pinned extract after it left the cache, so the proof
    is the recorded digests rather than where the file lies or what it is
    called: the catalog's member digest of the clip is the one its manifest
    states, and that manifest names the raw SHA-256 it was cut from. A small
    extract is never clipped (``source_passthrough`` reads the raw in place),
    so it has none.
    """
    from ghsci.loaders import _artifact_cache as ac

    if aoi_bbox is None:
        return None
    key = _prepared_osm_key(raw_content_sha256, aoi_bbox)
    cached = ac.lookup_cached(
        ctx, ac.durable_base(ctx, "prepared", tier=2) / key[:16], artifact_key=key
    )
    if cached is None:
        return None
    try:
        manifest = PreparedOsmManifest.model_validate_json(
            (cached.root_path / PREPARED_OSM_MANIFEST_NAME).read_text()
        )
        asset = PreparedOsmAsset(
            path=cached.root_path / PREPARED_OSM_PBF_NAME, **manifest.model_dump()
        )
        if (cached.member_sha256 or {}).get(
            PREPARED_OSM_PBF_NAME
        ) != asset.content_sha256:
            return None
        validate_prepared_osm_asset(
            asset,
            raw_content_sha256=raw_content_sha256,
            verify_content=verify_content,
        )
    except (OSError, ValueError):
        return None
    return asset


def _prepare_osm_asset(
    ctx: LoaderContext,
    raw: RawAsset,
    *,
    aoi_bbox: tuple[float, float, float, float] | None,
) -> tuple[PreparedOsmAsset, bool]:
    """Resolve or build the durable PBF shared by all OSM consumers."""
    from ghsci.loaders import _artifact_cache as ac

    if not raw.path.is_file():
        # ``fetch_raw`` hands over a pinned extract that has left the cache
        # only once it found the clip cut from those bytes (and verified it).
        reused = _cached_prepared_osm_asset(
            ctx, raw_content_sha256=raw.content_sha256, aoi_bbox=aoi_bbox
        )
        if reused is None:
            raise FileNotFoundError(
                f"OsmLoader: the extract {raw.path.name} is no longer cached "
                "and no clipped PBF cut from its bytes (SHA-256 "
                f"{raw.content_sha256}) remains."
            )
        return reused, True

    source_metadata = _optional_pbf_metadata(raw.path)
    raw_bytes = raw.path.stat().st_size
    should_extract = aoi_bbox is not None and raw_bytes >= _osm_clip.MIN_CLIP_BYTES

    # Small or already-local extracts are fastest and safest in place. The raw
    # landing is already durable and content-addressed; copying it would waste
    # disk without reducing the bytes any downstream parser reads.
    if not should_extract:
        asset = PreparedOsmAsset(
            path=raw.path,
            content_sha256=raw.content_sha256,
            raw_content_sha256=raw.content_sha256,
            requested_bounds=aoi_bbox,
            source_bounds=(source_metadata.bounds if source_metadata else None),
            source_replication_timestamp=(
                source_metadata.replication_timestamp if source_metadata else None
            ),
            extractor_version=PREPARED_OSM_EXTRACTOR_VERSION,
            completeness_strategy="source_passthrough",
            input_bytes=raw_bytes,
            output_bytes=raw_bytes,
            seeded_nodes=None,
        )
        validate_prepared_osm_asset(asset, raw_content_sha256=raw.content_sha256)
        return asset, True

    assert aoi_bbox is not None

    base = ac.durable_base(ctx, "prepared", tier=2)
    key = _prepared_osm_key(raw.content_sha256, aoi_bbox)
    landing_dir = base / key[:16]
    members = [PREPARED_OSM_PBF_NAME, PREPARED_OSM_MANIFEST_NAME]

    def _build(staging: Path) -> None:
        destination = staging / PREPARED_OSM_PBF_NAME
        extracted = clip_pbf_to_bbox(raw.path, aoi_bbox, destination)
        strategy: PreparedOsmStrategy = (
            extracted.completeness_strategy if extracted else "source_passthrough"
        )
        if not extracted:
            shutil.copy2(raw.path, destination)
        manifest = PreparedOsmManifest(
            content_sha256=sha256_file(destination),
            raw_content_sha256=raw.content_sha256,
            requested_bounds=aoi_bbox,
            source_bounds=(source_metadata.bounds if source_metadata else None),
            source_replication_timestamp=(
                source_metadata.replication_timestamp if source_metadata else None
            ),
            extractor_version=PREPARED_OSM_EXTRACTOR_VERSION,
            completeness_strategy=strategy,
            input_bytes=raw_bytes,
            output_bytes=destination.stat().st_size,
            seeded_nodes=(extracted.stats.seeded_nodes if extracted else None),
        )
        (staging / PREPARED_OSM_MANIFEST_NAME).write_text(
            manifest.model_dump_json(indent=2)
        )

    cached = ac.get_or_build_cached(
        ctx,
        landing_dir,
        members,
        _build,
        artifact_key=key,
        artifact_kind="osm_prepared_pbf",
        producer="ghsci.loaders.osm",
        producer_version=PREPARED_OSM_EXTRACTOR_VERSION,
        input_manifest={
            "raw_content_sha256": raw.content_sha256,
            "aoi_bbox": list(aoi_bbox),
            "consumer_relation_types": list(_osm_clip.CONSUMER_RELATION_TYPES),
            "backward_relation_depth": _osm_clip.BACKWARD_RELATION_DEPTH,
        },
        force=ctx.force_refresh,
    )
    landing = cached.root_path
    manifest = PreparedOsmManifest.model_validate_json(
        (landing / PREPARED_OSM_MANIFEST_NAME).read_text()
    )
    asset = PreparedOsmAsset(
        path=landing / PREPARED_OSM_PBF_NAME,
        **manifest.model_dump(),
    )
    verify_started = time.perf_counter()
    validate_prepared_osm_asset(asset, raw_content_sha256=raw.content_sha256)
    recorder = current_task_performance()
    if recorder is not None:
        recorder.add_phase("osm.prepare_verify", time.perf_counter() - verify_started)
    logging.getLogger("ghsci.loaders.osm").info(
        "OSM prepared PBF: %s -> %s (cache_hit=%s)",
        raw.path.name,
        asset.path.name,
        cached.outcome == "hit",
        extra={
            "event": "osm_prepared_asset",
            "component": "loaders",
            "loader_role": "osm",
            "cache_outcome": cached.outcome,
            "input_bytes": asset.input_bytes,
            "output_bytes": asset.output_bytes,
        },
    )
    return asset, cached.outcome == "hit"


def _bounds4(geometry: Any) -> tuple[float, float, float, float]:
    min_x, min_y, max_x, max_y = geometry.bounds
    return (float(min_x), float(min_y), float(max_x), float(max_y))


# A covering extract that dwarfs the AOI is a resolver failure, not an answer.
#
# Strict containment (see ``_resolve_auto_extract``) asks for an extract whose
# index geometry COVERS the buffered AOI. For a border-hugging AOI that is a
# trap: Andorra la Vella's buffer crosses into Spain and France, so the 469 km²
# Andorra extract — already cached, and the obvious right answer — is rejected,
# and the smallest extract that genuinely covers the buffer is `europe`
# (21,777,160 km² by Geofabrik's own index). Measured 2026-08-18: 32 GB
# downloaded and parsed to analyse a city of 12 km², 78 minutes of
# `data_preparation`, and the only failure in a nine-city sweep.
#
# Both sides are measured as bounding boxes, from the geometry already in hand,
# so the guard costs nothing and never loads the provider index — a covering
# first pick must stay index-free (``_resolve_auto_extract`` documents why).
# Bounding boxes inflate an irregular extract, which is why the ratio does the
# real work: Vaduz→alps is ~4,400x and passes, Andorra→europe is ~208,000x.
#
# Both conditions must hold to reject, so a genuinely large AOI still resolves:
# analysing all of Russia picks the Russia extract at a ratio near 1.
_EXTRACT_AREA_CEILING_KM2 = 1_000_000.0
_MAX_EXTRACT_AOI_RATIO = 10_000.0


def _bbox_area_km2(geometry: Any) -> float:
    """Approximate bounding-box area in km².

    A local equirectangular approximation: exact enough for a sanity cap that
    triggers orders of magnitude away from any legitimate pick, and it avoids
    dragging a projection dependency into extract resolution.
    """
    min_x, min_y, max_x, max_y = geometry.bounds
    km_per_degree_latitude = 110.574
    km_per_degree_longitude = 111.320 * math.cos(math.radians((min_y + max_y) / 2.0))
    # float(): shapely's ``bounds`` is untyped, so every term downstream of it is
    # ``Any`` and the declared ``float`` return would be unchecked.
    return float(
        abs(
            (max_x - min_x)
            * km_per_degree_longitude
            * (max_y - min_y)
            * km_per_degree_latitude
        )
    )


def _refuse_extract_that_dwarfs_the_aoi(extract: Any, geom: Any) -> None:
    """Raise when the only covering extract is absurd for this AOI."""
    extract_area = _bbox_area_km2(extract.geometry)
    if extract_area <= _EXTRACT_AREA_CEILING_KM2:
        return
    aoi_area = _bbox_area_km2(geom)
    if aoi_area <= 0 or extract_area <= _MAX_EXTRACT_AOI_RATIO * aoi_area:
        return
    raise ValueError(
        f"OsmLoader: the smallest extract covering this AOI is {extract.id!r}, "
        f"spanning {extract_area:,.0f} km² — {extract_area / aoi_area:,.0f}x the "
        f"{aoi_area:,.0f} km² area of interest. Downloading it would cost far "
        f"more than the analysis. This happens when the AOI crosses a national "
        f"border, so no country-sized extract contains it. Fix it by pinning a "
        f"specific PBF in the project's OSM source instead of auto-resolving, "
        f"or by reducing the region buffer so the AOI stays inside one country."
    )


def _smallest_truly_covering_extract(geom: Any, extract_source: str) -> Any:
    """The smallest extract of ``extract_source`` whose index geometry covers
    ``geom``, or ``None`` when no extract does."""

    from osmfinder import find_extracts_by_geometry
    from osmfinder.exceptions import GeometryNotCoveredError

    try:
        result = find_extracts_by_geometry(
            geom, source=extract_source, force_single_result=True
        )
    except GeometryNotCoveredError:
        return None
    return result.extracts[0]


def _sidecar_md5(response: Any) -> str | None:
    """The MD5 a ``.md5`` sidecar response names, lower-cased; ``None`` when the
    response is not a 200 carrying one."""
    text = response.text.strip()
    candidate = text.split()[0] if text else ""
    if (
        response.status_code == 200
        and len(candidate) == 32
        and all(character in "0123456789abcdefABCDEF" for character in candidate)
    ):
        return candidate.lower()
    return None


def _current_upstream_md5(url: str, *, timeout_seconds: float) -> str | None:
    """The MD5 the provider's sidecar names for ``url`` now, or ``None`` when it
    cannot be read. Asked only after a download failed its pinned MD5."""
    import httpx

    try:
        response = httpx.get(
            url + ".md5", follow_redirects=True, timeout=timeout_seconds
        )
    except httpx.HTTPError:
        return None
    return _sidecar_md5(response)


#: Default for ``OsmLoaderParams.reuse_cached_extract_max_age_days``.
DEFAULT_REUSE_CACHED_EXTRACT_MAX_AGE_DAYS = 15.0


def _fresh_cached_validator(
    extract_id: str,
    url: str,
    *,
    cache_catalog_path: Path,
    max_age_days: float,
) -> OsmUpstreamValidator | None:
    """The validator of the newest cached download of this extract, when it is
    at most ``max_age_days`` old and its bytes still verify; else ``None``.

    Geofabrik republishes every ``*-latest`` file daily, so the upstream MD5
    moves on before a second project nearby is created. Reusing a recent
    snapshot already on disk saves a multi-hundred-MB download; the project is
    still pinned to those exact bytes. Age is the download time.

    Only bytes a project pin already names are reused: the cache budget never
    evicts those (``enforce_shared_cache_budget``). An unpinned download could
    be evicted between this selection and the fetch, and the provider no
    longer serves that snapshot, so the new project would fail closed.
    """
    from ghsci.cache.artifacts import artifact_cache_for

    if max_age_days <= 0:
        return None
    cache = artifact_cache_for(str(cache_catalog_path.resolve()))
    cutoff = datetime.now(UTC) - timedelta(days=max_age_days)
    retained = cache.repository.list_retained_artifacts()
    candidates = sorted(
        (
            record
            for record in retained
            if record.artifact_kind == "osm_source_pbf"
            and record.state == "ready"
            and record.created_at >= cutoff
            and record.input_manifest.get("extract_id") == extract_id
            and record.input_manifest.get("source_uri") == url
            and record.input_manifest.get("upstream_validator_kind")
            in {"md5", "etag", "last_modified"}
        ),
        key=lambda record: record.created_at,
        reverse=True,
    )
    for record in candidates:
        if (
            cache.lookup(
                Path(record.landing_path).parent, artifact_key=record.artifact_key
            )
            is None
        ):
            continue
        manifest = record.input_manifest
        logging.getLogger("ghsci.loaders.osm").info(
            "OsmLoader: reusing cached %s downloaded %s (within %g days)",
            extract_id,
            record.created_at.isoformat(),
            max_age_days,
        )
        return OsmUpstreamValidator(
            kind=manifest["upstream_validator_kind"],
            value=str(manifest["upstream_validator"]),
        )
    return None


def _resolve_auto_extract(
    aoi_bbox: tuple[float, float, float, float] | list[float],
    extract_source: str = "any",
    *,
    sidecar_timeout_seconds: float = 30.0,
    reuse_cache_catalog_path: Path | None = None,
    reuse_max_age_days: float = 0.0,
) -> OsmExtractResolution:
    """Resolve an AOI to one immutable extract identity and typed validator.

    With ``reuse_cache_catalog_path`` set, a cached download of the chosen
    extract younger than ``reuse_max_age_days`` is selected instead of the
    snapshot the provider serves now (see ``_fresh_cached_validator``)."""

    import httpx
    import shapely.geometry
    from osmfinder import find_extracts_by_geometry

    geom = shapely.geometry.box(*aoi_bbox)
    extracts = find_extracts_by_geometry(
        geom, source=extract_source, allow_uncovered_geometry=True
    ).extracts
    # osmfinder's containment is tolerant — for Monaco it returns the country
    # extract for an AOI the extract's own index geometry covers 39% of, even
    # with allow_uncovered_geometry=False. The consumer contract downstream is
    # strict: NetworkLoader refuses a PBF whose header bbox misses the
    # acquisition area plus its 500 m guard. So trust the pick only when its
    # index geometry truly covers the AOI, and otherwise take the smallest
    # same-source extract that does (Monaco → the PACA region file, Vaduz →
    # alps). Border-hugging microstates are the shape that hits this.
    substituted = False
    if extracts and extracts[0].geometry.covers(geom):
        extract = extracts[0]
    else:
        extract = _smallest_truly_covering_extract(geom, extract_source)
        substituted = True
    if extract is None:
        raise ValueError(
            f"OsmLoader: no extract source covers AOI bbox "
            f"{tuple(aoi_bbox)!r} from provider {extract_source!r}."
        )
    if substituted:
        # Only the substitution can run away. When the provider's own pick
        # covers the AOI it IS the smallest containing extract by the
        # provider's own accounting, and there is nothing absurd to catch;
        # the escalation happens when the strict gate rejects that pick and
        # has to climb the hierarchy. Verified against the real index:
        # Geofabrik offers Andorra (781 km², does not cover the buffer) and
        # then nothing until europe (28,669,488 km²).
        _refuse_extract_that_dwarfs_the_aoi(extract, geom)
    # Logged AFTER the gate, and naming what was actually chosen. Logging the
    # candidate before the gate reported the extract the gate then discarded —
    # the Monaco line claimed the Monaco extract while the run used PACA, which
    # is precisely backwards in the case the warning exists to explain. The
    # substitution is worth a line on its own: otherwise the gate silently
    # swaps the provider's answer for a different file.
    if len(extracts) > 1 or (extracts and extract is not extracts[0]):
        logging.getLogger("ghsci.loaders.osm").warning(
            "OsmLoader: %d candidate extracts cover AOI %r from %r; using %r",
            len(extracts),
            tuple(aoi_bbox),
            extract_source,
            extract.id,
        )
    url = extract.url
    if reuse_cache_catalog_path is not None:
        reused = _fresh_cached_validator(
            extract.id,
            url,
            cache_catalog_path=reuse_cache_catalog_path,
            max_age_days=reuse_max_age_days,
        )
        if reused is not None:
            return OsmExtractResolution(
                extract_id=extract.id,
                url=url,
                validator=reused,
                extract_bounds=_bounds4(extract.geometry),
            )
    md5_url = url + ".md5"
    sidecar_error: str
    try:
        response = httpx.get(
            md5_url, follow_redirects=True, timeout=sidecar_timeout_seconds
        )
    except httpx.HTTPError as exc:
        sidecar_error = f"{type(exc).__name__}: {exc}"
    else:
        candidate = _sidecar_md5(response)
        if candidate is not None:
            return OsmExtractResolution(
                extract_id=extract.id,
                url=url,
                validator=OsmUpstreamValidator(kind="md5", value=candidate),
                extract_bounds=_bounds4(extract.geometry),
            )
        sidecar_error = (
            "invalid MD5 sidecar"
            if response.status_code == 200
            else f"status {response.status_code}"
        )
    logging.getLogger("ghsci.loaders.osm").warning(
        "OSM MD5 sidecar unavailable for %s (%s); using HTTP metadata",
        extract.id,
        sidecar_error,
    )
    try:
        head = httpx.head(url, follow_redirects=True, timeout=sidecar_timeout_seconds)
    except httpx.HTTPError as exc:
        raise ValueError(
            f"OsmLoader: MD5 sidecar at {md5_url} unavailable "
            f"({sidecar_error}) AND HEAD {url} failed "
            f"({type(exc).__name__}: {exc}). Cannot fingerprint."
        ) from exc
    if head.status_code >= 400:
        raise ValueError(
            f"OsmLoader: MD5 sidecar at {md5_url} unavailable "
            f"({sidecar_error}) AND HEAD {url} returned status "
            f"{head.status_code}. Cannot fingerprint."
        )
    if etag := head.headers.get("etag"):
        validator = OsmUpstreamValidator(kind="etag", value=etag)
    elif last_modified := head.headers.get("last-modified"):
        validator = OsmUpstreamValidator(kind="last_modified", value=last_modified)
    else:
        raise ValueError(
            f"OsmLoader: MD5 sidecar at {md5_url} unavailable "
            f"({sidecar_error}) and {url} exposes neither ETag nor "
            f"Last-Modified — cannot pin fingerprint."
        )
    return OsmExtractResolution(
        extract_id=extract.id,
        url=url,
        validator=validator,
        extract_bounds=_bounds4(extract.geometry),
    )


def _resolve_auto_extract_for_policy(
    aoi_bbox: tuple[float, float, float, float] | list[float],
    extract_source: str,
    *,
    sidecar_timeout_seconds: float,
    cache_catalog_path: Path | None,
    cache_enabled: bool,
    source_update_mode: SourceUpdateMode,
    reuse_max_age_days: float = DEFAULT_REUSE_CACHED_EXTRACT_MAX_AGE_DAYS,
) -> OsmExtractResolution:
    """Resolve the selected extract according to the run's source policy.

    ``use_available`` reads the durable catalog without touching the network,
    and on a miss reuses a cached download of the chosen extract younger than
    ``reuse_max_age_days``. The other modes revalidate the lightweight
    upstream metadata. Payload redownload is separately controlled by
    ``force_refresh``.
    """

    def _network_resolve() -> OsmExtractResolution:
        return _resolve_auto_extract(
            aoi_bbox,
            extract_source,
            sidecar_timeout_seconds=sidecar_timeout_seconds,
            reuse_cache_catalog_path=(
                cache_catalog_path if source_update_mode == "use_available" else None
            ),
            reuse_max_age_days=reuse_max_age_days,
        )

    if not cache_enabled:
        return _resolve_auto_extract(
            aoi_bbox,
            extract_source,
            sidecar_timeout_seconds=sidecar_timeout_seconds,
        )
    if cache_catalog_path is None:
        return _network_resolve()

    selector = tagged_digest(
        "osm_extract_selector_v1",
        [float(value) for value in aoi_bbox],
        extract_source,
    )

    def _decode(record: Any) -> OsmExtractResolution:
        # A KeyError or ValueError here is the catalog's repair signal: it
        # falls through to the network resolver and rewrites the row.
        #
        # extract_bounds is REQUIRED, not optional: legacy rows without it were
        # pinned before the strict containment gate existed, and the one row
        # this actually bites is exactly the failure being fixed — a pin whose
        # extract cannot cover its AOI (Monaco pinned to the Monaco country
        # extract) fails every subsequent run identically, because
        # use_available trusts the pin without ever re-resolving. The cost of
        # the strictness is one extra sidecar fetch per legacy pin, once.
        #
        # The bbox check is necessary-not-sufficient (index geometries are not
        # rectangles); the resolve-time gate in _resolve_auto_extract stays
        # authoritative. This guards the *reuse* of what that gate approved.
        bounds = [float(value) for value in record.metadata["extract_bounds"]]
        min_x, min_y, max_x, max_y = (float(value) for value in aoi_bbox)
        if not (
            bounds[0] <= min_x
            and bounds[1] <= min_y
            and bounds[2] >= max_x
            and bounds[3] >= max_y
        ):
            raise ValueError(
                f"pinned extract {record.metadata.get('extract_id')!r} bounds "
                f"{bounds} do not cover AOI {list(aoi_bbox)}; re-resolving"
            )
        return OsmExtractResolution(
            extract_id=str(record.metadata["extract_id"]),
            url=record.source_uri,
            validator=OsmUpstreamValidator(
                kind=record.metadata["validator_kind"],
                value=record.upstream_validator,
            ),
            extract_bounds=(bounds[0], bounds[1], bounds[2], bounds[3]),
        )

    return source_catalog_for(str(cache_catalog_path.resolve())).resolve(
        provider="osm_extract",
        source_key=selector,
        selector_fingerprint=selector,
        mode=source_update_mode,
        resolver=_network_resolve,
        encode=lambda resolved: (
            resolved.url,
            resolved.validator.value,
            {
                "extract_id": resolved.extract_id,
                "validator_kind": resolved.validator.kind,
                "extract_source": extract_source,
                "aoi_bbox": [float(value) for value in aoi_bbox],
                "extract_bounds": (
                    list(resolved.extract_bounds)
                    if resolved.extract_bounds is not None
                    else None
                ),
            },
        ),
        decode=_decode,
    )


#: QuackOSM reads DuckDB's settings through its one default connection, which the
#: whole process shares and which refuses a second thread. Projects prepare their data
#: on threads of one process, so they convert one at a time.
_CONVERTING = threading.Lock()


def _convert_pbf_to_parquet(**kwargs: Any) -> None:
    from quackosm import convert_pbf_to_parquet

    with _CONVERTING:
        # QuackOSM starts its queries' processes by the default method, which on
        # Linux before Python 3.14 is fork. A fork of a process with threads can
        # inherit a lock nobody will release: the child then hangs, and with it
        # every later conversion, which waits for this one.
        multiprocessing.set_start_method("forkserver", force=True)
        convert_pbf_to_parquet(**kwargs)


class OsmLoaderParams(BaseModel):
    """Validated input for ``OsmLoader``.

    Two modes supported (see module docstring): operator-supplied
    PBF (``source_path`` set) or AOI-driven auto-fetch
    (``source_path`` None + ``aoi_bbox`` set).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    require_network_coverage: bool = False
    """Resolver-owned. The legacy fold needs bounds on an unclipped source."""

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

    osm_extract_source: str = "Geofabrik"
    """Auto-fetch (Mode B) extract provider. One of: ``"Geofabrik"``
    (default), ``"BBBike"``, ``"OSMfr"``, ``"any"`` (osmfinder picks
    the smallest covering extract across all providers).
    ``"Geofabrik"`` is the default for research-grade
    reproducibility — daily snapshots with MD5 sidecars we verify
    against. ``"OSMfr"`` often means smaller downloads in Europe
    (finer sub-national granularity) but publishes no MD5 sidecar,
    so identity falls back to ETag/Last-Modified; ``"any"`` is
    byte-optimal but provider-nondeterministic."""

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

    reuse_cached_extract_max_age_days: float = Field(
        default=DEFAULT_REUSE_CACHED_EXTRACT_MAX_AGE_DAYS, ge=0
    )
    """Auto-fetch (Mode B): when a new AOI resolves to an extract already
    downloaded for another project, reuse that cached snapshot if it is at
    most this many days old instead of downloading the provider's current
    one. ``0`` always takes the current snapshot. "Check for updates" and
    "Refresh sources" ignore it."""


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
        # OSMnx simplifies a graph downloaded 500 m beyond the final network
        # polygon before truncating back to it. Auto-fetch must therefore choose
        # an extract covering that guard area as well as the project buffer.
        from ghsci.loaders.builtins.osm_network_extract import NETWORK_GUARD_M

        bbox = region_aoi_bbox(region, prefer_buffered=True, margin_m=NETWORK_GUARD_M)
        if bbox is None:
            return params
        return {**params, "aoi_bbox": bbox}

    @classmethod
    def downloads(cls, params: dict[str, Any], *, cached: bool) -> bool:
        """Whether ``prefetch_source`` has a source to fetch: no file was given, and a
        durable cache (``cached``) can keep one for the loader to find."""
        return cached and not params.get("source_path")

    @classmethod
    def prefetch_source(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        cache_dir: Path | None,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
        pinned: Mapping[str, ResolvedSource],
        force_refresh: bool = False,
    ) -> None:
        """Warm the Tier-1 extract cache ahead of this loader's serial slot.

        Called by the orchestrator's source-prefetch stage once the region
        upstream exists. Lands the exact artifact ``fetch_raw`` will look for
        (same ``_land_osm_extract`` path and key); the artifact catalog's
        lease means whichever of prefetch/loader arrives second joins the
        in-flight download instead of re-issuing it. No-op for operator
        uploads, unresolved bboxes, or scratch-only (no durable cache) runs —
        a per-run scratch landing cannot be warmed for another context.

        ``pinned`` is the project's pin, decided as the runner decides it, so
        this never lands a newer extract than the loader will accept.
        """
        if cache_dir is None or not cls.downloads(params, cached=cache_enabled):
            return
        merged = cls.resolve_runtime_params(
            params, upstreams, force_refresh=force_refresh
        )
        if merged.get("aoi_bbox") is None:
            return
        resolved = cls.resolve_source_with_context(
            merged,
            cache_catalog_path=cache_catalog_path,
            cache_enabled=cache_enabled,
            source_update_mode="use_available",
            pinned=pinned,
        )[""]
        if resolved.provider != "osm_extract":
            return
        validated = OsmLoaderParams.model_validate(merged)
        if (
            resolved.content_sha256 is not None
            and _cached_osm_extract(
                resolved,
                base_dir=cache_dir / "osm",
                cache_enabled=cache_enabled,
                cache_catalog_path=cache_catalog_path,
            )
            is None
        ):
            # A pinned extract that has left the cache is the loader's to
            # settle: it reruns from the project's clip of those bytes when
            # one is kept, which a download here would only fail ahead of.
            logging.getLogger("ghsci.loaders.osm").info(
                "OSM prefetch skipped: pinned extract %s is no longer cached",
                resolved.metadata.get("extract_id"),
            )
            return
        _land_osm_extract(
            resolved,
            fetch_timeout_seconds=validated.fetch_timeout_seconds,
            base_dir=cache_dir / "osm",
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            sidecar_timeout_seconds=validated.sidecar_timeout_seconds,
        )

    @classmethod
    def source_selector(cls, params: dict[str, Any]) -> dict[str, str]:
        """The one OSM source: an operator file by path, else the extract that
        covers the AOI from the chosen provider."""
        source_path = params.get("source_path")
        if source_path is not None:
            return {"": tagged_digest("osm_local", str(Path(source_path).resolve()))}
        aoi_bbox = params.get("aoi_bbox")
        if aoi_bbox is None:
            raise ValueError(
                "OsmLoader.resolve_source: Mode B (auto-fetch) requires "
                "params.aoi_bbox. Set source_path or aoi_bbox."
            )
        return {
            "": tagged_digest(
                "osm_extract_selector_v1",
                [float(value) for value in aoi_bbox],
                str(params.get("osm_extract_source", "Geofabrik")),
            )
        }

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
        """Select one immutable OSM source for fingerprinting and fetching.

        A project's own pin (``pinned[""]``) is the extract it reads: never
        re-resolved, and never moved by another project's update check."""
        return {
            "": cls._resolve_source(
                params,
                cache_catalog_path=cache_catalog_path,
                cache_enabled=cache_enabled,
                source_update_mode=source_update_mode,
                pin=pinned.get(""),
            )
        }

    @classmethod
    def source_changed(
        cls,
        pin: ProjectSourcePin,
        *,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
    ) -> bool | None:
        """Whether the provider now serves another extract than the project's
        pin (its MD5 sidecar or ETag), without touching the project's data.
        ``None`` for an operator file, or a pin saved without its source."""
        if pin.provider != "osm_extract" or pin.resolved_json is None:
            return None
        pinned = ResolvedSource.model_validate_json(pin.resolved_json)
        aoi_bbox = pinned.metadata.get("aoi_bbox")
        if not isinstance(aoi_bbox, list) or len(aoi_bbox) != 4:
            return None
        resolved = cls.resolve_source_with_context(
            {
                "aoi_bbox": aoi_bbox,
                "osm_extract_source": pinned.metadata.get("extract_source", "any"),
            },
            cache_catalog_path=cache_catalog_path,
            cache_enabled=cache_enabled,
            source_update_mode="check_for_updates",
            pinned={},
        )[""]
        return resolved.identity_sha256 != pin.identity_sha256

    @classmethod
    def _resolve_source(
        cls,
        params: dict[str, Any],
        *,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
        source_update_mode: SourceUpdateMode,
        pin: ResolvedSource | None,
    ) -> ResolvedSource:
        selector = cls.source_selector(params)[""]
        source_path = params.get("source_path")
        if source_path is not None:
            path = Path(source_path)
            if not path.is_file():
                raise FileNotFoundError(
                    f"OsmLoader.resolve_source: source_path {path!s} does not exist"
                )
            content_sha256 = sha256_file(path)
            return ResolvedSource(
                source_key=selector,
                provider="operator",
                source_uri=str(path.resolve()),
                identity_sha256=content_sha256,
                content_sha256=content_sha256,
                resolved_at=datetime.now(UTC),
                metadata={"fetch_mode": "operator"},
            )
        resolved = (
            pin
            if pin is not None and pin.provider == "osm_extract"
            else cls._resolve_extract(
                params,
                selector,
                cache_catalog_path=cache_catalog_path,
                cache_enabled=cache_enabled,
                source_update_mode=source_update_mode,
            )
        )
        # A snapshot a project was prepared from is known by its bytes as well
        # as its validator: that is what finds the clip cut from it once the
        # extract has left the cache, and what a re-download must reproduce.
        if (
            resolved.content_sha256 is None
            and cache_enabled
            and cache_catalog_path is not None
        ):
            resolved = resolved.model_copy(
                update={
                    "content_sha256": source_catalog_for(
                        str(cache_catalog_path.resolve())
                    ).pinned_content_sha256(
                        provider="osm_extract",
                        identity_sha256=resolved.identity_sha256,
                    )
                }
            )
        return resolved

    @staticmethod
    def _resolve_extract(
        params: dict[str, Any],
        selector: str,
        *,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
        source_update_mode: SourceUpdateMode,
    ) -> ResolvedSource:
        """The extract covering the AOI, chosen afresh (no pin to reuse)."""
        aoi_bbox = params["aoi_bbox"]
        extract_source = str(params.get("osm_extract_source", "Geofabrik"))
        resolution = _resolve_auto_extract_for_policy(
            aoi_bbox,
            extract_source,
            sidecar_timeout_seconds=float(params.get("sidecar_timeout_seconds", 30.0)),
            cache_catalog_path=cache_catalog_path,
            cache_enabled=cache_enabled,
            source_update_mode=source_update_mode,
            reuse_max_age_days=float(
                params.get(
                    "reuse_cached_extract_max_age_days",
                    DEFAULT_REUSE_CACHED_EXTRACT_MAX_AGE_DAYS,
                )
            ),
        )
        return ResolvedSource(
            source_key=selector,
            provider="osm_extract",
            source_uri=resolution.url,
            identity_sha256=tagged_digest(
                "osm_extract",
                resolution.extract_id,
                resolution.validator.kind,
                resolution.validator.value,
            ),
            validator_kind=resolution.validator.kind,
            validator_value=resolution.validator.value,
            selector_fingerprint=selector,
            resolved_at=datetime.now(UTC),
            metadata={
                "extract_id": resolution.extract_id,
                "extract_source": extract_source,
                "aoi_bbox": [float(value) for value in aoi_bbox],
                # Geofabrik replaces each region's file every day
                "replaced_in_place": True,
            },
        )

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
        # The runner always supplies this. Direct loader callers (unit-level
        # integrations and extension authors) still get the same one-resolution
        # contract by resolving once at this boundary.
        if ctx.resolved_sources.get("") is None:
            ctx = ctx.model_copy(
                update={
                    "resolved_sources": self.resolve_source_with_context(
                        ctx.params,
                        cache_catalog_path=ctx.cache_catalog_path,
                        cache_enabled=ctx.cache_enabled,
                        source_update_mode=ctx.source_update_mode,
                        pinned={},
                    )
                }
            )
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

        resolved = ctx.resolved_sources.get("")
        if resolved is None or resolved.content_sha256 is None:
            raise RuntimeError("operator OSM source was not resolved before fetch")
        sha256 = resolved.content_sha256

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
        extract identity ``(extract_id, validator_kind, validator_value)`` — all
        known *before* download. A rebuild (or a sibling project in the
        same region) reuses the cached extract instead of re-downloading;
        a new Geofabrik publication changes the upstream md5 → a new key →
        a fresh download. ``ctx.force_refresh`` re-downloads regardless.
        Falls back to per-run scratch when no ``cache_dir`` is plumbed.

        A pinned extract that has left the cache (``resolved.content_sha256``
        known, no artifact under its key) is not downloaded again while the
        clipped PBF cut from those bytes is still kept: the URL now serves a
        newer extract, and the clip holds everything the pinned one gave the
        project. The returned asset then names the evicted bytes, at the cache
        location they would land in (``metadata_json["raw_evicted"]``), and
        ``standardize`` reads the clip.
        """
        from ghsci.loaders import _artifact_cache as ac

        assert params.aoi_bbox is not None  # noqa: S101 — runtime-checked above
        resolved = ctx.resolved_sources.get("")
        if resolved is None or resolved.provider != "osm_extract":
            raise RuntimeError("remote OSM source was not resolved before fetch")
        base_dir = ac.durable_base(ctx, "osm", tier=1)
        extract_id = str(resolved.metadata["extract_id"])
        url = resolved.source_uri
        has_md5 = resolved.validator_kind == "md5"
        metadata_json: dict[str, Any] = {
            "format": "osm.pbf",
            "fetched_from": url,
            "fetch_mode": "auto",
            "extract_id": extract_id,
            "extract_source": params.osm_extract_source,
            "upstream_validator_kind": resolved.validator_kind,
            "upstream_validator": resolved.validator_value,
            "verified_md5": has_md5,
            "aoi_bbox": list(params.aoi_bbox),
        }
        if resolved.content_sha256 is not None and not ctx.force_refresh:
            evicted = self._evicted_pinned_extract(
                ctx, params, resolved, base_dir=base_dir, metadata_json=metadata_json
            )
            if evicted is not None:
                return evicted
        cached, file_name = _land_osm_extract(
            resolved,
            fetch_timeout_seconds=params.fetch_timeout_seconds,
            base_dir=base_dir,
            cache_enabled=ctx.cache_enabled,
            cache_catalog_path=ctx.cache_catalog_path,
            force=ctx.force_refresh,
            sidecar_timeout_seconds=params.sidecar_timeout_seconds,
        )
        landing = cached.root_path
        landing_pbf = landing / file_name
        # content_sha256 (the actual bytes' hash, distinct from the extract-
        # identity cache key) is recomputed from the cached file — a cheap
        # local hash vs a re-download, correct on both hit and miss.
        cached_sha256 = (cached.member_sha256 or {}).get(file_name)
        if cached_sha256 is None:
            cached_sha256 = sha256_file(landing_pbf)

        return RawAsset(
            path=landing_pbf,
            content_sha256=cached_sha256,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            original_name=file_name,
            metadata_json=metadata_json,
        )

    def _evicted_pinned_extract(
        self,
        ctx: LoaderContext,
        params: OsmLoaderParams,
        resolved: ResolvedSource,
        *,
        base_dir: Path,
        metadata_json: dict[str, Any],
    ) -> RawAsset | None:
        """The pinned extract's asset when it has left the cache and its clip
        has not; ``None`` while the extract itself is still cached, or when no
        verified clip of its bytes remains (then it is fetched as before)."""
        pinned_sha256 = resolved.content_sha256
        assert pinned_sha256 is not None  # noqa: S101 — checked by the caller
        if (
            _cached_osm_extract(
                resolved,
                base_dir=base_dir,
                cache_enabled=ctx.cache_enabled,
                cache_catalog_path=ctx.cache_catalog_path,
            )
            is not None
        ):
            return None
        clip = _cached_prepared_osm_asset(
            ctx,
            raw_content_sha256=pinned_sha256,
            aoi_bbox=params.aoi_bbox,
            verify_content=True,
        )
        if clip is None:
            return None
        logging.getLogger("ghsci.loaders.osm").info(
            "OSM extract %s left the cache; rerunning from its clipped PBF %s",
            resolved.metadata["extract_id"],
            clip.content_sha256,
            extra={
                "event": "osm_pinned_extract_evicted",
                "component": "loaders",
                "loader_role": "osm",
            },
        )
        file_name = _extract_file_name(resolved)
        return RawAsset(
            path=base_dir / _extract_cache_key(resolved) / file_name,
            content_sha256=pinned_sha256,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            original_name=file_name,
            metadata_json={**metadata_json, "raw_evicted": True},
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

        prepare_started = time.monotonic()
        prepared_osm, prepared_cache_hit = _prepare_osm_asset(
            ctx, raw, aoi_bbox=params.aoi_bbox
        )
        # Legacy network construction requires bounds for an unmodified PBF.
        # The exact guarded polygon is still checked by the network loader.
        if (
            params.require_network_coverage
            and prepared_osm.completeness_strategy == "source_passthrough"
            and prepared_osm.source_bounds is None
        ):
            from ghsci.storage.errors import ExpectationSuiteFailed

            raise ExpectationSuiteFailed(
                "The OSM file has no coverage bounds. Choose an extract with "
                "declared bounds covering the network and its 500 m buffer.",
                context={
                    "error_code": "osm_source_coverage_unknown",
                    "ingestion_run_id": str(ctx.ingestion_run_id),
                },
            )
        prepare_seconds = time.monotonic() - prepare_started

        # Durable, content-addressed Standardized parse (Tier-2 artifact cache).
        # The runner re-invokes the whole fetch→standardize→to_curated chain on
        # every apply (the ``reused`` ingestion_run flag governs status, not the
        # data path), so without this the PBF would be re-parsed by QuackOSM on
        # every rebuild — the "PBF tax". Geographic extraction is cached
        # independently above: a tag change re-parses the small prepared source
        # but does not rescan the regional PBF. ``get_or_build`` skips the parse
        # on a hit; ``force_refresh`` revalidates the whole source path.
        # Tier-2 namespace = the artifact KIND ("standardized"); ctx.artifact_dir
        # is already the per-role durable dir (``…/artifacts/<project>/osm``).
        base = ac.durable_base(ctx, "standardized", tier=2)
        key = ac.fingerprint(
            prepared_osm.content_sha256,
            params.tags_filter,
            params.keep_all_tags,
            list(params.aoi_bbox) if params.aoi_bbox else None,
            "prepared-geoparquet-v1",
        )

        def _parse(staging: Path) -> None:
            with task_performance_phase("standardize"):
                _convert_pbf_to_parquet(
                    pbf_path=prepared_osm.path,
                    tags_filter=params.tags_filter,
                    geometry_filter=aoi_geom,
                    result_file_path=staging / "osm.parquet",
                    keep_all_tags=params.keep_all_tags,
                    verbosity_mode="silent",
                    # QuackOSM's own scratch workspace — distinct from the durable
                    # landing the helper promotes.
                    working_directory=ctx.work_dir / "quackosm",
                )

        cached = ac.get_or_build_cached(
            ctx,
            base / key[:16],
            ["osm.parquet"],
            _parse,
            artifact_key=key,
            artifact_kind="osm_standardized_geoparquet",
            producer="ghsci.loaders.osm",
            producer_version="prepared-geoparquet-v1",
            input_manifest={
                "prepared_content_sha256": prepared_osm.content_sha256,
                "tags_filter": params.tags_filter,
                "keep_all_tags": params.keep_all_tags,
                "aoi_bbox": list(params.aoi_bbox) if params.aoi_bbox else None,
            },
            force=ctx.force_refresh,
        )
        landing = cached.root_path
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
                PREPARED_OSM_METADATA_KEY: prepared_osm.model_dump(mode="json"),
                "prepared_osm_cache_hit": prepared_cache_hit,
                "prepared_osm_seconds": prepare_seconds,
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
