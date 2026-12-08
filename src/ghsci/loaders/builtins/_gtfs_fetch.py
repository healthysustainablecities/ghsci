"""The GTFS catalogue, and downloading a feed from it.

Used by ``GtfsLoader.resolve_runtime_params`` when a ``sources.gtfs`` entry
carries a ``fetch`` spec instead of an uploaded ``source_path``, and by the
settings page's list (``rank_candidates``). Providers:

- **mobilitydatabase** (keyless) — the MobilityData public feeds CSV
  (``files.mobilitydatabase.org/feeds_v2.csv``) lists every feed with its
  bounding box + a MobilityData-hosted ``urls.latest`` zip. The list ranks its
  rows against the study area; download pulls the catalogue row's URL for the
  feed id (no auth), or a pinned dataset's own copy.
- **transitland** (API key, download only) — the list does not offer it (the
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
import lzma
import re
import shutil
import tempfile
import time
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile, ZipInfo

import pyarrow as pa
import shapely
from pydantic import BaseModel, ConfigDict, Field, model_validator
from shapely.geometry.base import BaseGeometry

from ghsci.loaders._download import (
    atomic_write,
    download_to_file,
    open_public,
    single_flight,
    without_query,
)
from ghsci.settings.gtfs_links import with_query

GtfsProvider = Literal["mobilitydatabase", "transitland", "url"]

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


_RETIRED_KEYS = frozenset({"download_url", "sha256", "pinned_for"})


class GtfsFetchSpec(BaseModel):
    """One feed's auto-fetch intent. Lives in a ``sources.gtfs[i].params.fetch``;
    carries everything the loader needs to download at apply (no re-discovery)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: GtfsProvider
    feed_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._~-]*$")
    """Aggregator feed id (MobilityData id / Transitland onestop_id), or a name the
    settings page gives a linked feed. The catalogue URL is derived from it on the
    server, so no character may change the path."""
    url: str | None = Field(default=None, max_length=2048)
    """A link to a GTFS zip (``provider="url"`` only): https, no credentials, and
    fetched from the public internet only. The project keeps it without
    its query string, which may hold its key: that is kept apart
    (``ghsci.launch.gtfs_link_keys``) and given back as ``link_query`` to fetch."""
    dataset_id: str | None = None
    """One Mobility Database copy of the feed (``{feed_id}-{YYYYMMDDHHMM}``). It
    never changes, so a re-run reads the same file. ``None``: the latest copy.
    Which copy of a latest feed or a link a project reads is its pin's to say
    (the runner keeps it), not the settings'."""
    force_refetch: bool = False
    timeout_s: float = 600.0

    @model_validator(mode="after")
    def _a_link_is_https(self) -> GtfsFetchSpec:
        if (self.provider == "url") != (self.url is not None):
            raise ValueError("a url belongs to provider 'url', and only to it")
        if self.url is not None:
            link = urlsplit(self.url)
            if (
                link.scheme != "https"
                or not link.hostname
                or link.username is not None
                or link.password is not None
                or link.port not in (None, 443)
            ):
                raise ValueError(
                    "A link to a GTFS file must be an https address, with no name or "
                    "password in it and no other port."
                )
        return self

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
    def _drop_retired_keys(cls, data: Any) -> Any:
        # Configs saved before the server resolved URLs itself carry the URL the
        # selector saw. It is never fetched; dropping it keeps them loadable.
        # ``sha256`` and ``pinned_for`` are deprecated: which copy a project reads
        # is the runner's pin now. Accepted and ignored for one release, so older
        # drafts and snapshots still load.
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k not in _RETIRED_KEYS}
        return data


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", value)[:120]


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
                f"GTFS catalogue read failed: HTTP {resp.status_code} for {url}"
            )
        return resp.read().decode(resp.encoding or "utf-8")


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
        # list down when a usable copy is already on disk.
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


def _plain_https(url: str) -> bool:
    link = urlsplit(url)
    return link.scheme == "https" and bool(link.hostname) and link.port in (None, 443)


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
    area: BaseGeometry,
    q: str | None = None,
) -> tuple[list[Candidate], list[Candidate]]:
    """``(feeds, wide)``: the catalogue feeds worth checking for a study area,
    best first.

    A catalogue box is extracted from every stop of a feed, so one stray stop
    (at (0, 0), an error the canonical validator flags as ``point_near_origin``)
    stretches it across a continent: a box only decides which feeds to check, and
    the settings page lists a feed once its check finds stops in the area.

    Without ``q``: feeds whose box intersects the study area itself (not its
    bounding box). A box far larger than the area, or a broken one (impossible
    coordinates, or stretched to (0, 0)), puts the feed in ``wide``, checked only
    on demand. A feed with no box is left out: it is found by search. With ``q``:
    up to 50 feeds whose operator, name or place contains it, anywhere. A feed
    replaced by another row (``redirect.id``) is left out.

    Score = coverage × specificity^0.5 of the catalogue box against the area's
    bounding box (coverage: the share of the area the box covers; specificity:
    how much of the box is the area). Current feeds come before expired ones,
    then by score, then official first."""
    ids = {row["id"] for row in rows}
    needle = _folded(q.strip()) if q and q.strip() else None
    area_bbox: Bbox = area.bounds
    area_size = max(_area(area_bbox), 1e-12)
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
        elif box is None or not shapely.box(*_clipped(box)).intersects(area):
            continue
        if box is None:
            score, wide = 0.0, False
        else:
            w, s_, e, n = _clipped(box)
            inter = _area(
                (
                    max(w, area_bbox[0]),
                    max(s_, area_bbox[1]),
                    min(e, area_bbox[2]),
                    min(n, area_bbox[3]),
                )
            )
            size = max(_area((w, s_, e, n)), 1e-12)
            score = (inter / area_size) * min(1.0, area_size / size) ** 0.5
            wide = _broken(box) or size > _WIDE_RATIO * area_size
        # Only plain https is ever fetched: a feed with neither a hosted copy nor
        # a keyless https link of its own cannot be added from the list.
        downloadable = bool((row.get("urls.latest") or "").strip()) or (
            _plain_https((row.get("urls.direct_download") or "").strip())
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


def fetch_key(spec: GtfsFetchSpec) -> str:
    """A fetched feed's name until it is downloaded (``feed_dates`` keys): its
    provider, id and, when pinned, its copy, so two copies of one feed differ."""
    copy = f":{spec.dataset_id}" if spec.dataset_id else ""
    return f"fetch:{spec.provider}:{spec.feed_id}{copy}"


def _broken(box: Bbox) -> bool:
    """A box no real network has: impossible coordinates, or stretched to (0, 0)
    by a stray stop across more than 5 degrees."""
    w, s, e, n = box
    impossible = not (-180 <= w <= e <= 180 and -90 <= s <= n <= 90)
    touches_origin = abs(w) < 1e-6 or abs(s) < 1e-6
    return impossible or (touches_origin and (e - w > 5 or n - s > 5))


def _clipped(box: Bbox) -> Bbox:
    w, s, e, n = box
    return (max(w, -180.0), max(s, -90.0), min(e, 180.0), min(n, 90.0))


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
    link_query: str | None = None,
    transport: Any = None,
    cache_catalog_path: Path | None = None,
    cache_enabled: bool = True,
    deadline_s: float | None = None,
    expected_sha256: str | None = None,
    cache_scope: str | None = None,
) -> Path:
    """Download the feed described by ``spec`` to an **identity-addressed**
    ``.zip`` (keyed by provider + feed id + download URL — NOT by content: a
    feed re-published at the same URL is served from cache until
    ``force_refetch``) and return its path. Every copy returned is also kept by
    its content (``keep_copy``), and a pinned read (``expected_sha256``) looks
    there first, so a forced refetch for one project never takes another
    project's pinned copy. With a catalog bound, the zip lands
    as a leased, budgeted Tier-1 artifact with the download URL recorded in its
    input manifest; without one, the plain filesystem primitive keeps tests
    working.

    ``link_query`` is a link's kept query string (its key), put back on the URL
    for this request only: the cache key is a digest of the URL, and the
    manifest records it without its query.

    ``expected_sha256`` is the project's pinned copy: a download or cached copy
    with other bytes is refused (``SourcePinUnavailable``), a download before it
    lands, so the cache never keeps a copy the pin refuses.

    ``cache_scope`` is one owner's cache slot (``link_cache_scope``), for a link
    another owner's project pins: read and written there, beside that owner's
    copy in the shared slot and never over it. A pinned copy is still read from
    the shared slot when that holds the pin (it was pinned there before another
    owner pinned the link), never downloaded again.
    """
    from ghsci.loaders import _artifact_cache as ac

    url = download_url_for(
        spec,
        api_key=api_key,
        cache_dir=cache_dir,
        transport=transport,
        link_query=link_query,
    )
    feed_name, shared_key, shared_dir = _slot(spec, url, cache_dir, None)
    if expected_sha256 is not None:
        # the pinned copy, kept apart from the slot another project's update
        # check may have moved on (``keep_copy`` below)
        root = ac.kept_copy(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=shared_dir,
            artifact_key=shared_key,
            content_id=expected_sha256,
        )
        if root is not None:
            return root / feed_name
    if cache_scope is not None and expected_sha256 is not None:
        shared = _pinned_shared_copy(
            spec, url, cache_dir, cache_catalog_path, cache_enabled, expected_sha256
        )
        if shared is not None:
            return shared
    _, key, landing_dir = _slot(spec, url, cache_dir, cache_scope)
    with single_flight(key):
        artifact = ac.get_or_build_cached_at(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=landing_dir,
            members=[feed_name],
            build=lambda staging: _download_feed_member(
                spec,
                url,
                staging / feed_name,
                api_key=api_key,
                transport=transport,
                deadline_s=deadline_s,
                expected_sha256=expected_sha256,
            ),
            artifact_key=key,
            artifact_kind="gtfs_feed_zip",
            producer="ghsci.loaders.gtfs_fetch",
            producer_version="1",
            input_manifest={
                "provider": spec.provider,
                "feed_id": spec.feed_id,
                "download_url": without_query(url),
            },
            force=spec.force_refetch,
        )
    path = artifact.root_path / feed_name
    _check_pin(spec, path, expected_sha256)
    digest = (artifact.member_sha256 or {}).get(feed_name)
    if digest is not None:
        ac.keep_copy(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=shared_dir,
            artifact_key=shared_key,
            content_id=digest,
            root=artifact.root_path,
            members=[feed_name],
            artifact_kind="gtfs_feed_zip",
            producer="ghsci.loaders.gtfs_fetch",
        )
    return path


def _slot(
    spec: GtfsFetchSpec, url: str, cache_dir: Path, cache_scope: str | None
) -> tuple[str, str, Path]:
    """The feed's member name, cache key and landing dir."""
    from ghsci.loaders import _artifact_cache as ac

    feed_name = (
        f"{_safe_name(spec.feed_id)}_"
        f"{hashlib.sha256(spec.feed_id.encode()).hexdigest()[:12]}.zip"
    )
    key = ac.fingerprint(
        "gtfs_feed",
        spec.provider,
        spec.feed_id,
        url,
        *([] if cache_scope is None else [cache_scope]),
    )
    return feed_name, key, Path(cache_dir) / spec.provider / key


def link_cache_scope(owner_id: str | None) -> str:
    """The cache slot of one owner's copy of a link (``fetch_feed``'s
    ``cache_scope``); no owner, as without sign-in, is one owner."""
    return f"owner:{owner_id or '-'}"


def _pinned_shared_copy(
    spec: GtfsFetchSpec,
    url: str,
    cache_dir: Path,
    cache_catalog_path: Path | None,
    cache_enabled: bool,
    expected_sha256: str,
) -> Path | None:
    """The shared slot's cached copy when it is the pinned one; never downloads."""
    from ghsci.loaders import _artifact_cache as ac

    feed_name, key, landing_dir = _slot(spec, url, cache_dir, None)
    cached = ac.lookup_cached_at(
        cache_enabled=cache_enabled,
        cache_catalog_path=cache_catalog_path,
        landing_dir=landing_dir,
        artifact_key=key,
    )
    digests = {} if cached is None else cached.member_sha256 or {}
    if cached is None or digests.get(feed_name) != expected_sha256:
        return None
    return cached.root_path / feed_name


def _check_pin(spec: GtfsFetchSpec, path: Path, expected_sha256: str | None) -> None:
    """Refuse a copy of a pinned feed that is not the pinned one."""
    if expected_sha256 is None:
        return
    from ghsci.loaders.pins import SourcePinUnavailable

    with path.open("rb") as fh:
        found = hashlib.file_digest(fh, "sha256").hexdigest()
    if found != expected_sha256:
        raise SourcePinUnavailable(
            f"Transit timetable {spec.feed_id}",
            "the copy this project was prepared from is no longer served "
            f"(SHA-256 {expected_sha256}, now {found})",
        )


def _download_feed_member(
    spec: GtfsFetchSpec,
    url: str,
    dest: Path,
    *,
    api_key: str | None,
    transport: Any,
    deadline_s: float | None = None,
    expected_sha256: str | None = None,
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
        deadline_s=deadline_s,
    )
    # Before it lands in the cache: a pinned feed's other copy is never kept.
    _check_pin(spec, dest, expected_sha256)


def download_url_for(
    spec: GtfsFetchSpec,
    *,
    api_key: str | None,
    cache_dir: Path | None,
    transport: Any,
    link_query: str | None = None,
) -> str:
    """The URL the feed is fetched from; for a link, with its kept query
    (``link_query``) put back. Never logged: it may hold a key."""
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
    if spec.provider == "url" and spec.url is not None:
        return with_query(spec.url, link_query)
    if spec.provider == "transitland":
        if not api_key:
            raise GtfsApiKeyMissing(
                "Transitland feed download requires an API key — set "
                "GHSCI_GTFS__TRANSITLAND_API_KEY."
            )
        return f"{_TRANSITLAND_BASE}/feeds/{spec.feed_id}/download_latest_feed_version"
    raise ValueError(f"unknown GTFS provider {spec.provider!r}")


class GtfsFeedRefused(ValueError):
    """A GTFS zip too large, or too compressible, to open safely. Coded as the
    settings page codes a timetable it cannot read, so the run's failure says so."""

    error_code = "gtfs_feed_unreadable"


UNREADABLE: tuple[type[Exception], ...] = (
    BadZipFile,
    OSError,
    ValueError,
    KeyError,
    OverflowError,
    # A number too big for gtfs-kit's column (``headway_secs`` is Int16): pandas 3.1
    # refuses it, where 3.0 wrapped 40000 round to -25536.
    TypeError,
    csv.Error,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    RuntimeError,
    NotImplementedError,
    pa.ArrowException,
)
"""What reading a GTFS file that is not one raises, from the zip to the CSV parser:
a refusal (``GtfsFeedRefused``), a bad encoding, pandas' and pyarrow's ``ValueError``,
a missing member or column; ``zipfile`` raises ``zlib.error``, ``lzma.LZMAError`` or
``EOFError`` for a corrupt member, ``RuntimeError`` for an encrypted one and
``NotImplementedError`` for an unknown compression; ``OverflowError`` for a date or a
size past what Python holds; pyarrow its own ``ArrowException``."""


def check_feed_zip(path: Path) -> None:
    """Refuse a GTFS zip that would unpack to more than the largest real feed, or
    whose files compress like a zip bomb. Every reader (preflight, loader) calls
    this before opening the zip; the sizes come from the zip directory, which is
    also what bounds ``zipfile`` while it decompresses."""
    with ZipFile(path) as zf:
        check_feed_members(zf.infolist())


def check_feed_members(members: list[ZipInfo]) -> None:
    """:func:`check_feed_zip` on a zip already open (a range-read one)."""
    unzipped = sum(m.file_size for m in members)
    if unzipped > _MAX_FEED_UNZIPPED_BYTES:
        raise GtfsFeedRefused(
            "This GTFS file unpacks to more than "
            f"{_MAX_FEED_UNZIPPED_BYTES // 2**30} GB, which is more than any real feed."
        )
    # Members under the per-member floor below can still add up: the whole zip
    # must not expand like a bomb either.
    if unzipped > 16 * 2**20 and unzipped > _MAX_MEMBER_RATIO * max(
        1, sum(m.compress_size for m in members)
    ):
        raise GtfsFeedRefused(
            "This GTFS file is not a normal timetable zip: as a whole it expands "
            f"more than {_MAX_MEMBER_RATIO} times."
        )
    if any(
        m.file_size > 2**20 and m.file_size > _MAX_MEMBER_RATIO * m.compress_size
        for m in members
    ):
        raise GtfsFeedRefused(
            "This GTFS file is not a normal timetable zip: a file inside expands "
            f"more than {_MAX_MEMBER_RATIO} times."
        )


def is_zip_of_feeds(members: list[ZipInfo]) -> bool:
    """A zip with no ``stops.txt`` of its own but zips inside: one feed per zip
    (Melbourne's PTV publishes one per mode)."""
    names = [m.filename.rsplit("/", 1)[-1].lower() for m in members]
    return "stops.txt" not in names and any(n.endswith(".zip") for n in names)


@contextmanager
def gtfs_parts(path: Path) -> Iterator[list[Path]]:
    """The GTFS feeds in ``path``: itself, or, for a zip of feeds, each inner zip
    that holds a ``stops.txt``, extracted (and checked like any feed) to a
    temporary directory that lasts as long as the block. The outer zip is checked
    before anything is extracted, and the feeds inside unpack to no more in all
    than one feed may."""
    check_feed_zip(path)
    with ZipFile(path) as zf:
        members = zf.infolist()
        if not is_zip_of_feeds(members):
            yield [path]
            return
        with tempfile.TemporaryDirectory(prefix="ghsci-gtfs-parts-") as tmp:
            parts: list[Path] = []
            unzipped = 0
            inner = [m for m in members if m.filename.lower().endswith(".zip")]
            if sum(m.file_size for m in inner) > _MAX_FEED_DOWNLOAD_BYTES:
                raise GtfsFeedRefused(
                    "This GTFS file holds more than "
                    f"{_MAX_FEED_DOWNLOAD_BYTES // 2**30} GB of timetables."
                )
            for n, info in enumerate(sorted(inner, key=lambda m: m.filename)):
                part = Path(tmp) / f"{n}.zip"
                with zf.open(info) as src, part.open("wb") as out:
                    shutil.copyfileobj(src, out, 2**20)
                check_feed_zip(part)
                with ZipFile(part) as feed:
                    if not is_zip_of_feeds(feed.infolist()) and any(
                        m.filename.rsplit("/", 1)[-1] == "stops.txt"
                        for m in feed.infolist()
                    ):
                        parts.append(part)
                        unzipped += sum(m.file_size for m in feed.infolist())
                if unzipped > _MAX_FEED_UNZIPPED_BYTES:
                    raise GtfsFeedRefused(
                        "The timetables in this GTFS file unpack to more than "
                        f"{_MAX_FEED_UNZIPPED_BYTES // 2**30} GB in all."
                    )
            yield parts
