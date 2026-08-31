"""Discover + download GTFS feeds for an AOI from an aggregator.

Used by ``GtfsLoader.resolve_runtime_params`` (Mode B) when a ``sources.gtfs``
entry carries a ``fetch`` spec instead of an uploaded ``source_path``, and by the
``GET /catalog/gtfs-feeds`` discovery endpoint. Two providers:

- **mobilitydatabase** (keyless) — the MobilityData public feeds CSV
  (``files.mobilitydatabase.org/feeds_v2.csv``) lists every feed with its
  bounding box + a MobilityData-hosted ``urls.latest`` zip. Discovery filters
  rows whose bbox intersects the AOI; download pulls ``urls.latest`` (no auth).
- **transitland** (API key) — ``GET /api/v2/rest/feeds?bbox=…&apikey=KEY`` for
  discovery; download via ``/feeds/{onestop_id}/download_latest_feed_version``.

Downloads reuse the shared ``ghsci.loaders._download.download_to_file`` streaming/
atomic helper into a content-addressed file under ``<cache_dir>``. ``transport`` is
an injection seam for tests (an ``httpx.MockTransport``); production passes ``None``.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ghsci.loaders._download import atomic_write, download_to_file, single_flight

GtfsProvider = Literal["mobilitydatabase", "transitland"]
GtfsCandidateMatchQuality = Literal["verified", "weak_metadata", "rejected"]

_MOBILITYDB_FEEDS_CSV = "https://files.mobilitydatabase.org/feeds_v2.csv"
_TRANSITLAND_BASE = "https://api.transit.land/api/v2/rest"

# The MobilityData catalogue moves on the scale of weeks, so a day of staleness
# costs nothing and saves re-pulling 2.5 MB on every search.
_MOBILITYDB_CSV_TTL_S = 24 * 60 * 60

# A bbox is (west, south, east, north) in EPSG:4326.
Bbox = tuple[float, float, float, float]


class GtfsFetchSpec(BaseModel):
    """One feed's auto-fetch intent. Lives in a ``sources.gtfs[i].params.fetch``;
    carries everything the loader needs to download at apply (no re-discovery)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: GtfsProvider
    feed_id: str
    """Aggregator feed id (MobilityData id / Transitland onestop_id)."""
    download_url: str | None = None
    """Keyless direct download (MobilityData ``urls.latest``). Transitland leaves
    this ``None`` — its download URL is built from ``feed_id`` + the operator key
    at apply time."""
    force_refetch: bool = False
    timeout_s: float = 600.0


class GtfsFeedCandidate(BaseModel):
    """One discovered feed, normalised across providers for the selector UI."""

    model_config = ConfigDict(extra="forbid")

    id: str
    provider: GtfsProvider
    name: str
    operator: str | None = None
    location: str | None = None
    bbox: Bbox | None = None
    license: str | None = None
    download_url: str | None = None
    """Keyless direct download when the provider exposes one (MobilityData)."""
    match_quality: GtfsCandidateMatchQuality | None = None
    rejection_reason: str | None = None


def _bbox_intersects(a: Bbox, b: Bbox) -> bool:
    aw, as_, ae, an = a
    bw, bs, be, bn = b
    return not (be < aw or bw > ae or bn < as_ or bs > an)


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", value)[:120]


# ---------------------------------------------------------------------------
# Discovery (endpoint only — the loader downloads a pre-selected feed).
# ---------------------------------------------------------------------------


def discover_feeds(
    bbox: Bbox,
    provider: GtfsProvider,
    *,
    api_key: str | None = None,
    cache_dir: Path | None = None,
    transport: Any = None,
    timeout_s: float = 60.0,
) -> list[GtfsFeedCandidate]:
    """Candidate GTFS feeds whose coverage bbox intersects ``bbox``."""
    if provider == "mobilitydatabase":
        return _discover_mobilitydb(
            bbox, cache_dir=cache_dir, transport=transport, timeout_s=timeout_s
        )
    if provider == "transitland":
        return _discover_transitland(
            bbox, api_key=api_key, transport=transport, timeout_s=timeout_s
        )
    raise ValueError(f"unknown GTFS provider {provider!r}")


def _read_text(
    url: str,
    *,
    transport: Any,
    timeout_s: float,
    headers: dict[str, str] | None = None,
) -> str:
    import httpx

    t = transport if transport is not None else httpx.HTTPTransport(retries=3)
    timeout = httpx.Timeout(timeout_s, connect=30.0)
    with httpx.Client(transport=t, follow_redirects=True, timeout=timeout) as client:
        resp = client.get(url, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(
                f"GTFS discovery failed: HTTP {resp.status_code} for {url}"
            )
        return resp.text


def _discover_mobilitydb(
    bbox: Bbox, *, cache_dir: Path | None, transport: Any, timeout_s: float
) -> list[GtfsFeedCandidate]:
    text = _mobilitydb_csv_text(
        cache_dir=cache_dir, transport=transport, timeout_s=timeout_s
    )
    out: list[GtfsFeedCandidate] = []
    for row in csv.DictReader(io.StringIO(text)):
        if row.get("data_type") != "gtfs" or row.get("status") != "active":
            continue
        feed_bbox = _row_bbox(row)
        if feed_bbox is None or not _bbox_intersects(bbox, feed_bbox):
            continue
        # The MobilityData-hosted latest zip is keyless and stable; fall back to
        # the provider's direct_download only when there's no hosted copy.
        download = (
            row.get("urls.latest") or row.get("urls.direct_download") or ""
        ).strip()
        if not download:
            continue
        location = " · ".join(
            p
            for p in (
                row.get("location.municipality"),
                row.get("location.subdivision_name"),
                row.get("location.country_code"),
            )
            if p
        )
        out.append(
            GtfsFeedCandidate(
                id=row["id"],
                provider="mobilitydatabase",
                name=(row.get("name") or row.get("provider") or row["id"]).strip(),
                operator=(row.get("provider") or None),
                location=location or None,
                bbox=feed_bbox,
                license=(row.get("urls.license") or None),
                download_url=download,
            )
        )
    return out


def _mobilitydb_csv_text(
    *, cache_dir: Path | None, transport: Any, timeout_s: float
) -> str:
    """The feeds CSV text — cached on disk for ``_MOBILITYDB_CSV_TTL_S`` when
    ``cache_dir`` is set.

    The cache used to be keyed on existence alone, which meant the first search a
    deployment ever ran pinned its view of the catalogue forever: a feed added or
    re-hosted upstream stayed invisible until someone deleted the file by hand. A
    day is the right order — 2.5 MB over a 0.2s fetch, against a catalogue that
    moves on the scale of weeks."""
    if cache_dir is None:
        return _read_text(
            _MOBILITYDB_FEEDS_CSV, transport=transport, timeout_s=timeout_s
        )
    cached = Path(cache_dir) / "mobilitydb_feeds_v2.csv"
    if _is_fresh(cached, _MOBILITYDB_CSV_TTL_S):
        return cached.read_text()
    try:
        text = _read_text(
            _MOBILITYDB_FEEDS_CSV, transport=transport, timeout_s=timeout_s
        )
    except RuntimeError:
        # Stale beats nothing: a transient upstream failure should not take
        # discovery down when a usable copy is already on disk.
        if cached.exists():
            return cached.read_text()
        raise
    cached.parent.mkdir(parents=True, exist_ok=True)
    # Atomic, because two searches can refresh concurrently (the verify pool runs
    # several threads) and a half-written CSV parses as a truncated catalogue
    # rather than as an error.
    atomic_write(cached, lambda part: part.write_text(text))
    return text


def _is_fresh(path: Path, ttl_s: float) -> bool:
    try:
        return (time.time() - path.stat().st_mtime) < ttl_s
    except OSError:
        return False


def _row_bbox(row: dict[str, str]) -> Bbox | None:
    try:
        w = float(row["location.bounding_box.minimum_longitude"])
        s = float(row["location.bounding_box.minimum_latitude"])
        e = float(row["location.bounding_box.maximum_longitude"])
        n = float(row["location.bounding_box.maximum_latitude"])
    except (KeyError, ValueError):
        return None
    return (w, s, e, n)


def _discover_transitland(
    bbox: Bbox, *, api_key: str | None, transport: Any, timeout_s: float
) -> list[GtfsFeedCandidate]:
    if not api_key:
        raise GtfsApiKeyMissing(
            "Transitland feed discovery requires an API key — set "
            "GHSCI_GTFS__TRANSITLAND_API_KEY (a free key from transit.land)."
        )
    w, s, e, n = bbox
    # The key rides the `apikey` HEADER, never the query string: URLs land
    # verbatim in exception text, logs and cache manifests, and
    # redaction.py's query scrubbing should be defence-in-depth, not the
    # only thing between a credential and a support bundle.
    url = f"{_TRANSITLAND_BASE}/feeds?bbox={w},{s},{e},{n}&spec=gtfs"
    import json

    payload = json.loads(
        _read_text(
            url,
            transport=transport,
            timeout_s=timeout_s,
            headers={"apikey": api_key},
        )
    )
    out: list[GtfsFeedCandidate] = []
    for feed in payload.get("feeds", []):
        onestop = feed.get("onestop_id")
        if not onestop:
            continue
        lic = feed.get("license") or {}
        out.append(
            GtfsFeedCandidate(
                id=onestop,
                provider="transitland",
                name=(feed.get("name") or onestop),
                operator=_transitland_operator(feed),
                location=None,
                bbox=None,
                license=(lic.get("spdx_identifier") or lic.get("url") or None),
                download_url=None,
            )
        )
    return out


def _transitland_operator(feed: dict[str, Any]) -> str | None:
    operators = feed.get("operators") or []
    if operators and isinstance(operators[0], dict):
        name = operators[0].get("name")
        return str(name) if name else None
    return None


class GtfsApiKeyMissing(RuntimeError):
    """Raised when a keyed provider (Transitland) is used without a configured key."""


# ---------------------------------------------------------------------------
# Download (loader only — a pre-selected feed → local .zip).
# ---------------------------------------------------------------------------


def fetch_feed(
    spec: GtfsFetchSpec,
    cache_dir: Path,
    *,
    api_key: str | None = None,
    transport: Any = None,
    cache_catalog_path: Path | None = None,
    cache_enabled: bool = True,
) -> Path:
    """Download the feed described by ``spec`` to an **identity-addressed**
    ``.zip`` (keyed by provider + feed id — NOT by content: a re-hosted feed
    with the same id is served from cache until ``force_refetch``) and return
    its path. With a catalog bound, the zip lands as a leased, budgeted Tier-1
    artifact with the download URL recorded in its input manifest; without
    one, the plain filesystem primitive keeps tests working.
    """
    from ghsci.loaders import _artifact_cache as ac

    feed_name = (
        f"{_safe_name(spec.feed_id)}_"
        f"{hashlib.sha256(spec.feed_id.encode()).hexdigest()[:12]}.zip"
    )
    key = ac.fingerprint("gtfs_feed", spec.provider, spec.feed_id)
    with single_flight(key):
        artifact = ac.get_or_build_cached_at(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=Path(cache_dir) / spec.provider / key,
            members=[feed_name],
            build=lambda staging: _download_feed_member(
                spec,
                staging / feed_name,
                api_key=api_key,
                transport=transport,
            ),
            artifact_key=key,
            artifact_kind="gtfs_feed_zip",
            producer="ghsci.loaders.gtfs_fetch",
            producer_version="1",
            input_manifest={
                "provider": spec.provider,
                "feed_id": spec.feed_id,
                # Identity, not content: recorded so an operator can see what
                # the artifact was fetched FROM even though it does not key it.
                "download_url": spec.download_url,
            },
            force=spec.force_refetch,
        )
    return artifact.root_path / feed_name


def _download_feed_member(
    spec: GtfsFetchSpec, dest: Path, *, api_key: str | None, transport: Any
) -> None:
    """Catalog `build` body: bool swallowed (a feed 404 is an error here).

    Keyed providers take the credential as a HEADER so it can never surface
    in exception text or the artifact manifest."""
    download_to_file(
        _download_url_for(spec, api_key=api_key),
        dest,
        timeout_s=spec.timeout_s,
        transport=transport,
        headers={"apikey": api_key} if api_key else None,
        label="GTFS feed fetch",
    )


def _download_url_for(spec: GtfsFetchSpec, *, api_key: str | None) -> str:
    if spec.provider == "mobilitydatabase":
        if not spec.download_url:
            raise ValueError(
                f"mobilitydatabase fetch for {spec.feed_id!r} has no download_url"
            )
        return spec.download_url
    if spec.provider == "transitland":
        if not api_key:
            raise GtfsApiKeyMissing(
                "Transitland feed download requires an API key — set "
                "GHSCI_GTFS__TRANSITLAND_API_KEY."
            )
        return f"{_TRANSITLAND_BASE}/feeds/{spec.feed_id}/download_latest_feed_version"
    raise ValueError(f"unknown GTFS provider {spec.provider!r}")
