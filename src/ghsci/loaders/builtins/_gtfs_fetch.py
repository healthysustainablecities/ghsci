"""Discover + download GTFS feeds for an AOI from an aggregator.

Used by ``GtfsLoader.resolve_runtime_params`` (Mode B) when a ``sources.gtfs``
entry carries a ``fetch`` spec instead of an uploaded ``source_path``, and by the
settings discovery endpoint. Providers:

- **mobilitydatabase** (keyless) — the MobilityData public feeds CSV
  (``files.mobilitydatabase.org/feeds_v2.csv``) lists every feed with its
  bounding box + a MobilityData-hosted ``urls.latest`` zip. Discovery filters
  rows whose bbox intersects the AOI; download pulls the catalogue row's URL
  for the feed id (no auth).
- **transitland** (API key, download only) — discovery no longer offers it (the
  catalogue above mirrors its feeds), but a project that already fetches one
  still downloads via ``/feeds/{onestop_id}/download_latest_feed_version``.

The server works out every download URL from the provider + feed id; it never
downloads a URL a client or a project config supplies.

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
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from zipfile import ZipFile

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci.loaders._download import (
    atomic_write,
    download_to_file,
    open_public,
    single_flight,
)

GtfsProvider = Literal["mobilitydatabase", "transitland"]
GtfsCandidateMatchQuality = Literal["verified", "weak_metadata", "rejected"]

_MOBILITYDB_FEEDS_CSV = "https://files.mobilitydatabase.org/feeds_v2.csv"
_MOBILITYDB_DATASET = (
    "https://files.mobilitydatabase.org/{feed}/{dataset}/{dataset}.zip"
)
_TRANSITLAND_BASE = "https://api.transit.land/api/v2/rest"

# The MobilityData catalogue moves on the scale of weeks, so a day of staleness
# costs nothing and saves re-pulling 2.5 MB on every search.
_MOBILITYDB_CSV_TTL_S = 24 * 60 * 60

# A bbox is (west, south, east, north) in EPSG:4326.
Bbox = tuple[float, float, float, float]

# The largest real feed in the catalogue is the GB aggregate: 1.83 GB zipped,
# 11.2 GB unzipped. Across 42 real feeds no file inside compressed beyond 38:1,
# while a zip bomb runs near 1000:1.
_MAX_FEED_DOWNLOAD_BYTES = 2 * 2**30
_MAX_FEED_UNZIPPED_BYTES = 16 * 2**30
_MAX_MEMBER_RATIO = 100


class GtfsFetchSpec(BaseModel):
    """One feed's auto-fetch intent. Lives in a ``sources.gtfs[i].params.fetch``;
    carries everything the loader needs to download at apply (no re-discovery)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: GtfsProvider
    feed_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._~-]*$")
    """Aggregator feed id (MobilityData id / Transitland onestop_id). The download
    URL is derived from it on the server, so no character may change the path."""
    dataset_id: str | None = None
    """One Mobility Database copy of the feed (``{feed_id}-{YYYYMMDDHHMM}``). It
    never changes, so a re-run reads the same file. ``None``: the latest copy."""
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    """The SHA-256 of the file that was added. A download or cached copy that
    differs is refused (``GtfsFeedChanged``), never used."""
    force_refetch: bool = False
    timeout_s: float = 600.0

    @model_validator(mode="after")
    def _dataset_of_this_feed(self) -> GtfsFetchSpec:
        if self.dataset_id is not None and (
            self.provider != "mobilitydatabase"
            or not re.fullmatch(rf"{re.escape(self.feed_id)}-\d{{12}}", self.dataset_id)
        ):
            raise ValueError(
                f"dataset_id {self.dataset_id!r} is not a Mobility Database copy of "
                f"{self.feed_id!r}"
            )
        return self

    @model_validator(mode="before")
    @classmethod
    def _drop_client_url(cls, data: Any) -> Any:
        # Configs saved before the server resolved URLs itself carry the URL the
        # selector saw. It is never fetched; dropping it keeps them loadable.
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k != "download_url"}
        return data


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
    *,
    cache_dir: Path | None = None,
    transport: Any = None,
    timeout_s: float = 60.0,
) -> list[GtfsFeedCandidate]:
    """Mobility Database feeds whose coverage bbox intersects ``bbox``."""
    return _discover_mobilitydb(
        bbox, cache_dir=cache_dir, transport=transport, timeout_s=timeout_s
    )


def _read_text(
    url: str,
    *,
    transport: Any,
    timeout_s: float,
    headers: dict[str, str] | None = None,
) -> str:
    with open_public(
        url, timeout_s=timeout_s, transport=transport, headers=headers
    ) as resp:
        if resp.status_code != 200:
            raise RuntimeError(
                f"GTFS discovery failed: HTTP {resp.status_code} for {url}"
            )
        return resp.read().decode(resp.encoding or "utf-8")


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
        download = _row_url(row)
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


def _row_url(row: dict[str, str]) -> str:
    # The MobilityData-hosted latest zip is keyless and stable; fall back to
    # the provider's direct_download only when there's no hosted copy.
    return (row.get("urls.latest") or row.get("urls.direct_download") or "").strip()


@lru_cache(maxsize=1)
def _mobilitydb_urls(text: str) -> dict[str, str]:
    """Feed id -> download URL, parsed once per catalogue text."""
    return {
        row["id"]: url
        for row in csv.DictReader(io.StringIO(text))
        if (url := _row_url(row))
    }


@lru_cache(maxsize=1)
def _catalogue(text: str) -> tuple[dict[str, str], ...]:
    """The catalogue's GTFS rows, parsed once per catalogue text."""
    return tuple(
        row
        for row in csv.DictReader(io.StringIO(text))
        if row.get("data_type") == "gtfs"
    )


def catalogue_rows(
    *, cache_dir: Path | None, transport: Any = None, timeout_s: float = 60.0
) -> tuple[dict[str, str], ...]:
    """Every GTFS row of the Mobility Database catalogue (24 h disk cache)."""
    return _catalogue(
        _mobilitydb_csv_text(
            cache_dir=cache_dir, transport=transport, timeout_s=timeout_s
        )
    )


# A feed is "current" while its latest copy covers today, by the catalogue's
# own validator. "inactive" (expired) and "deprecated" feeds stay listed: their
# copy still serves a study of an earlier year, and they tell the user their
# city's feed exists.
_CURRENT = frozenset({"active", "future", "development"})
_EXPIRED = frozenset({"inactive", "deprecated"})
# Boxes this much larger than the study area are national or international
# feeds: listed apart, so a city's own operators come first.
_WIDE_RATIO = 1000


class Candidate(BaseModel):
    """One catalogue feed near (or matching a search for) the study area."""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["mobilitydatabase"] = "mobilitydatabase"
    feed_id: str
    operator: str
    name: str | None
    place: str | None
    official: bool
    status: Literal["current", "expired"]
    score: float
    bbox: Bbox | None
    downloadable: bool
    license_url: str | None


def _area(box: Bbox) -> float:
    return max(box[2] - box[0], 0.0) * max(box[3] - box[1], 0.0)


def _folded(text: str) -> str:
    import unicodedata

    return "".join(
        c
        for c in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(c)
    )


def rank_candidates(
    rows: tuple[dict[str, str], ...],
    area_bbox: Bbox,
    country: str | None,
    q: str | None = None,
) -> tuple[list[Candidate], list[Candidate]]:
    """``(feeds, wide)``: the catalogue feeds for a study area, best first.

    Without ``q``: feeds whose catalogue box touches the area, plus feeds with
    no box in the area's country. With ``q``: up to 50 feeds whose operator,
    name or place contains it, anywhere. A feed replaced by another row
    (``redirect.id``) is left out. Nothing else is filtered on the catalogue's
    metadata: its boxes and places are often wrong, so they only rank.

    Score = coverage × specificity^0.5 of the catalogue box against the area
    box (coverage: the share of the area the box covers; specificity: how much
    of the box is the area). Current feeds come before expired ones, then by
    score, then official first."""
    ids = {row["id"] for row in rows}
    needle = _folded(q.strip()) if q and q.strip() else None
    area = max(_area(area_bbox), 1e-12)
    picked: list[tuple[Candidate, bool]] = []
    for row in rows:
        status = row.get("status", "")
        if status not in _CURRENT and status not in _EXPIRED:
            continue
        if (row.get("redirect.id") or "").strip() in ids:
            continue
        box = _row_bbox(row)
        place = ", ".join(
            p
            for p in (
                row.get("location.municipality"),
                row.get("location.subdivision_name"),
                row.get("location.country_code"),
            )
            if p
        )
        operator = (row.get("provider") or row.get("name") or row["id"]).strip()
        if needle is not None:
            haystack = _folded(" ".join((operator, row.get("name") or "", place)))
            if needle not in haystack:
                continue
        elif box is None:
            if (
                not country
                or (row.get("location.country_code") or "").upper() != country.upper()
            ):
                continue
        elif not _bbox_intersects(area_bbox, box):
            continue
        if box is None:
            score, wide = 0.0, False
        else:
            w, s_, e, n = box
            inter = _area(
                (
                    max(w, area_bbox[0]),
                    max(s_, area_bbox[1]),
                    min(e, area_bbox[2]),
                    min(n, area_bbox[3]),
                )
            )
            score = (inter / area) * min(1.0, area / max(_area(box), 1e-12)) ** 0.5
            touches_origin = abs(w) < 1e-6 or abs(s_) < 1e-6
            wide = _area(box) > _WIDE_RATIO * area or (
                touches_origin and (e - w > 5 or n - s_ > 5)
            )
        downloadable = bool((row.get("urls.latest") or "").strip()) or (
            bool((row.get("urls.direct_download") or "").strip())
            and (row.get("urls.authentication_type") or "0") == "0"
        )
        picked.append(
            (
                Candidate(
                    feed_id=row["id"],
                    operator=operator,
                    name=(row.get("name") or "").strip() or None,
                    place=place or None,
                    official=row.get("is_official") == "True",
                    status="current" if status in _CURRENT else "expired",
                    score=round(score, 6),
                    bbox=box,
                    downloadable=downloadable,
                    license_url=(row.get("urls.license") or "").strip() or None,
                ),
                wide,
            )
        )
    picked.sort(
        key=lambda pair: (
            pair[0].status != "current",
            -pair[0].score,
            not pair[0].official,
            pair[0].operator.casefold(),
        )
    )
    if needle is not None:
        picked = picked[:50]
    return [c for c, wide in picked if not wide], [c for c, wide in picked if wide]


def _row_bbox(row: dict[str, str]) -> Bbox | None:
    try:
        w = float(row["location.bounding_box.minimum_longitude"])
        s = float(row["location.bounding_box.minimum_latitude"])
        e = float(row["location.bounding_box.maximum_longitude"])
        n = float(row["location.bounding_box.maximum_latitude"])
    except (KeyError, ValueError):
        return None
    return (w, s, e, n)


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
    ``.zip`` (keyed by provider + feed id + download URL — NOT by content: a
    feed re-published at the same URL is served from cache until
    ``force_refetch``) and return its path. With a catalog bound, the zip lands
    as a leased, budgeted Tier-1 artifact with the download URL recorded in its
    input manifest; without one, the plain filesystem primitive keeps tests
    working.
    """
    from ghsci.loaders import _artifact_cache as ac

    url = download_url_for(
        spec, api_key=api_key, cache_dir=cache_dir, transport=transport
    )
    feed_name = (
        f"{_safe_name(spec.feed_id)}_"
        f"{hashlib.sha256(spec.feed_id.encode()).hexdigest()[:12]}.zip"
    )
    key = ac.fingerprint("gtfs_feed", spec.provider, spec.feed_id, url)
    with single_flight(key):
        artifact = ac.get_or_build_cached_at(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=Path(cache_dir) / spec.provider / key,
            members=[feed_name],
            build=lambda staging: _download_feed_member(
                spec,
                url,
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
                "download_url": url,
            },
            force=spec.force_refetch,
        )
    path = artifact.root_path / feed_name
    _check_sha256(spec, path)
    return path


class GtfsFeedChanged(ValueError):
    """The feed's file is not the one that was added (its SHA-256 differs)."""

    error_code = "gtfs_feed_changed"


def _check_sha256(spec: GtfsFetchSpec, path: Path) -> None:
    if spec.sha256 is None:
        return
    with path.open("rb") as fh:
        found = hashlib.file_digest(fh, "sha256").hexdigest()
    if found != spec.sha256:
        raise GtfsFeedChanged(
            f"The timetable {spec.feed_id} is not the copy that was added: it has "
            "changed since. Use the newer copy in the public transport settings."
        )


def _download_feed_member(
    spec: GtfsFetchSpec,
    url: str,
    dest: Path,
    *,
    api_key: str | None,
    transport: Any,
) -> None:
    """Catalog `build` body: bool swallowed (a feed 404 is an error here).

    Only Transitland gets the key, as a HEADER so it can never surface in
    exception text or the artifact manifest; ``download_to_file`` drops it on a
    redirect to another host."""
    download_to_file(
        url,
        dest,
        timeout_s=spec.timeout_s,
        transport=transport,
        headers={"apikey": api_key}
        if api_key and spec.provider == "transitland"
        else None,
        label="GTFS feed fetch",
        max_bytes=_MAX_FEED_DOWNLOAD_BYTES,
        # Catalogue URLs include publishers' own direct-download links.
        public_only=True,
    )
    # Before it lands in the cache: a pinned feed's other copy is never kept.
    _check_sha256(spec, dest)


def download_url_for(
    spec: GtfsFetchSpec,
    *,
    api_key: str | None,
    cache_dir: Path | None,
    transport: Any,
) -> str:
    if spec.provider == "mobilitydatabase" and spec.dataset_id is not None:
        return _MOBILITYDB_DATASET.format(feed=spec.feed_id, dataset=spec.dataset_id)
    if spec.provider == "mobilitydatabase":
        text = _mobilitydb_csv_text(
            cache_dir=cache_dir, transport=transport, timeout_s=60.0
        )
        url = _mobilitydb_urls(text).get(spec.feed_id)
        if not url:
            raise ValueError(
                f"Mobility Database has no feed {spec.feed_id!r}. "
                "Pick the feed again from the list, or upload the file."
            )
        return url
    if spec.provider == "transitland":
        if not api_key:
            raise GtfsApiKeyMissing(
                "Transitland feed download requires an API key — set "
                "GHSCI_GTFS__TRANSITLAND_API_KEY."
            )
        return f"{_TRANSITLAND_BASE}/feeds/{spec.feed_id}/download_latest_feed_version"
    raise ValueError(f"unknown GTFS provider {spec.provider!r}")


class GtfsFeedRefused(ValueError):
    """A GTFS zip too large, or too compressible, to open safely."""


def check_feed_zip(path: Path) -> None:
    """Refuse a GTFS zip that would unpack to more than the largest real feed, or
    whose files compress like a zip bomb. Every reader (preflight, loader) calls
    this before opening the zip; the sizes come from the zip directory, which is
    also what bounds ``zipfile`` while it decompresses."""
    with ZipFile(path) as zf:
        members = zf.infolist()
    if sum(m.file_size for m in members) > _MAX_FEED_UNZIPPED_BYTES:
        raise GtfsFeedRefused(
            "This GTFS file unpacks to more than "
            f"{_MAX_FEED_UNZIPPED_BYTES // 2**30} GB, which is more than any real feed."
        )
    if any(
        m.file_size > 2**20 and m.file_size > _MAX_MEMBER_RATIO * m.compress_size
        for m in members
    ):
        raise GtfsFeedRefused(
            "This GTFS file is not a normal timetable zip: a file inside expands "
            f"more than {_MAX_MEMBER_RATIO} times."
        )
