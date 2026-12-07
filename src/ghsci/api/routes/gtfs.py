"""The public transport settings' endpoints, all project-scoped: the ranked
timetable list, each timetable's quick check, the days and hours, and the
download and full check when a timetable is added. They read the project's
draft; they never persist configuration.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import gettempdir
from typing import Any, Literal, NamedTuple
from uuid import UUID

import httpx
from fastapi import APIRouter, Query, Request
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry

from ghsci._abort import bind_abort_check
from ghsci.api.auth_dependencies import request_owner_id
from ghsci.api.auth_errors import RateLimitedProblem
from ghsci.api.dependencies import (
    DbGateDep,
    GtfsLinkKeysDep,
    ProjectConfigRepoDep,
    get_control_plane,
    get_deployment,
    get_geocoder,
    get_gtfs_link_keys,
)
from ghsci.api.errors import (
    GtfsBusy,
    GtfsCatalogueUnavailable,
    GtfsCheckedOnAdd,
    GtfsDaysInvalid,
    GtfsFeedUnreadable,
    GtfsLinkRefused,
    GtfsNoStudyArea,
)
from ghsci.api.middleware.ratelimit import charge, report_quota
from ghsci.api.openapi import problem_responses, rate_limited
from ghsci.api.region_service import RegionPreviewRequest, preview_region
from ghsci.auth.errors import RateLimitedError
from ghsci.auth.ratelimit import RequestRateLimiter
from ghsci.bundled_data import example_asset_paths, resolve_source_locator
from ghsci.caching import get_cache
from ghsci.catalog.resolution import resolve_source_selection
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders._download import (
    PublicFetchRefused,
    RangeFile,
    RangesUnsupported,
    bind_download_progress,
)
from ghsci.loaders.builtins import _gtfs_fetch, _mdb_api
from ghsci.loaders.builtins._gtfs_check import (
    _MAX_MEMBER_BYTES,
    FullCheck,
    QuickCheck,
    full_check,
    quick_check,
)
from ghsci.loaders.builtins._gtfs_days import (
    FeedDates,
    Pick,
    RouteFilter,
    anchor,
    days_of_entries,
    feed_profile,
    pick_days,
    service_profile,
)
from ghsci.loaders.builtins._gtfs_fetch import (
    UNREADABLE,
    Candidate,
    GtfsFetchSpec,
    check_feed_members,
    check_feed_zip,
    is_zip_of_feeds,
    link_cache_scope,
)
from ghsci.loaders.builtins._mdb_api import Dataset
from ghsci.loaders.builtins.gtfs import GtfsLoaderParams
from ghsci.loaders.taxonomies.gtfs_vocab import (
    DayOfWeek,
    TimeWindow,
    resolve_service_days,
    time_window_to_hhmm,
)
from ghsci.settings import SourceSelection
from ghsci.settings.deployment import GtfsSettings
from ghsci.settings.gtfs_links import feed_source, split_link, with_query
from ghsci.settings.project_config import ProjectConfig
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.cache_catalog import (
    CacheCatalogRepository,
    ProjectSourcePin,
)
from ghsci.storage.sqlite.backend import default_control_db_path
from ghsci.uploads import user_uploads_root

_LOG = logging.getLogger(__name__)

project_router = APIRouter(prefix="/api/v1/projects", tags=["gtfs"])


def _checked_source_path(source_path: str, request: Request) -> str:
    # ``package://`` bundled-asset locator → absolute path (else unchanged);
    # a malformed locator raises ValueError → 400, same as any bad path.
    source_path = str(resolve_source_locator(source_path))
    deployment = get_deployment(request)
    uploads_dir = getattr(getattr(deployment, "storage", None), "uploads_dir", None)
    if uploads_dir is None:
        return source_path
    # Per-user root (§6.1): a path copied from another user resolves outside
    # this root and is refused, exactly like any path outside the sandbox.
    root = Path(user_uploads_root(uploads_dir, request_owner_id(request))).resolve()
    path = Path(source_path).resolve()
    # Same exact-file allowlist as the apply path (source_canonicalization):
    # the bundled example feed lives outside uploads_dir by design; without
    # this, the settings page refuses a feed the apply accepts.
    if path in example_asset_paths():
        return str(path)
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("source_path must point to an uploaded GTFS file.") from exc
    return str(path)


def _gtfs_cache_dir(request: Request) -> Path:
    deployment = get_deployment(request)
    if deployment is not None:
        return Path(deployment.cache.dir_for("gtfs"))
    return Path(gettempdir()) / "ghsci-gtfs-cache"


# --- Project-scoped: the settings page's list and its per-row checks ---------
#
# The server owns every URL and every geometry: the study area is the project
# draft's region, buffered as the loader buffers it, and a feed is named by its
# catalogue id. Both routes are GETs, so they hold no maintenance lease, and
# each check is bounded (range reads, a deadline, four at a time).

_CHECK_SLOTS = threading.BoundedSemaphore(4)
#: A catalogue feed id, as a path parameter and in a download's body.
_FEED_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._~-]*$"


@contextmanager
def _check_slot() -> Iterator[None]:
    """One of the four check slots for the body, or ``GtfsBusy`` (503) now."""
    if not _CHECK_SLOTS.acquire(blocking=False):
        raise GtfsBusy()
    try:
        yield
    finally:
        _CHECK_SLOTS.release()


def _iso_days(profile: dict[date, int]) -> dict[str, int]:
    """A day profile as the JSON the check cache stores."""
    return {day.isoformat(): count for day, count in profile.items()}


# What a feed that cannot be fetched or read raises: the fetch's errors and the
# reader's (``_gtfs_fetch.UNREADABLE``, from the zip to the CSV parser).
_UNREADABLE: tuple[type[Exception], ...] = (
    PublicFetchRefused,
    httpx.HTTPError,
    *UNREADABLE,
)
# A timetable's days, read with range requests, take at most this long.
_DAYS_DEADLINE_S = 10.0
_CHECKS_PER_OWNER = RequestRateLimiter(max_requests=600, window_s=600)
_CHECKS_GLOBAL = RequestRateLimiter(max_requests=3000, window_s=600)


class GtfsCandidates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    area_bbox: tuple[float, float, float, float]
    feeds: list[Candidate]
    """Feeds whose catalogue box intersects the study area, current before
    expired, best coverage first; the page lists each once its check finds stops
    in the area. With a search, the matches anywhere."""
    wide: list[Candidate]
    """National and international feeds (a box far larger than the area) and
    feeds with a broken box: checked only on demand."""
    link_keys: bool = False
    """This server can keep the key a pasted link carries in its query string,
    sealed apart from the project (``gtfs.link_secret_keys`` is set). Without it,
    the page refuses a link with a query string before adding it."""


async def _study_area(
    project_id: UUID, request: Request, repo: Any, gate: Any
) -> BaseGeometry:
    """The draft's study area, buffered as the loader reads it."""
    draft = await gate.run(
        lambda: repo.get_draft(ProjectId(project_id)), label="gtfs:draft"
    )
    return await _area_of(draft, request)


async def _area_of(draft: dict[str, Any] | None, request: Request) -> BaseGeometry:
    region = (draft or {}).get("region")
    if not region:
        raise GtfsNoStudyArea()

    body = RegionPreviewRequest(region=region, include_geometry=True)
    summary = await run_in_threadpool(
        preview_region,
        body,
        geocoder=get_geocoder(request) if body.region.kind == "place" else None,
        deployment=get_deployment(request),
        owner_id=request_owner_id(request),
    )
    geometry = summary.buffer_geojson or summary.geometry_geojson
    if geometry is None:
        raise GtfsNoStudyArea()
    return shape(geometry.get("geometry", geometry))


@project_router.get(
    "/{project_id}/gtfs/candidates",
    response_model=GtfsCandidates,
    responses=problem_responses(409),
)
async def gtfs_candidates(
    project_id: UUID,
    request: Request,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
    link_keys: GtfsLinkKeysDep,
    q: str | None = Query(default=None, max_length=100),
) -> Any:
    """Catalogue feeds for the study area, ranked; no feed is downloaded."""
    area = await _study_area(project_id, request, repo, gate)
    try:
        rows = await run_in_threadpool(
            _gtfs_fetch.catalogue_rows, cache_dir=_gtfs_cache_dir(request)
        )
    except (RuntimeError, httpx.HTTPError) as exc:
        raise GtfsCatalogueUnavailable() from exc
    feeds, wide = _gtfs_fetch.rank_candidates(rows, area, q)
    return GtfsCandidates(
        area_bbox=area.bounds, feeds=feeds, wide=wide, link_keys=link_keys.kept
    ).model_dump(mode="json")


@project_router.get(
    "/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}",
    response_model=QuickCheck,
    responses={**problem_responses(409, 422), **rate_limited()},
)
async def gtfs_feed_check(
    project_id: UUID,
    request: Request,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
    feed_id: str = PathParam(pattern=_FEED_ID_PATTERN),
) -> Any:
    """One feed's facts for the study area, read with range requests."""
    _count_check(request)
    area = await _study_area(project_id, request, repo, gate)
    try:
        url = await run_in_threadpool(
            _gtfs_fetch.download_url_for,
            GtfsFetchSpec(provider="mobilitydatabase", feed_id=feed_id),
            api_key=None,
            cache_dir=_gtfs_cache_dir(request),
            transport=None,
        )
    except ValueError as exc:
        raise NotFoundError(str(exc), context={"feed_id": feed_id}) from exc
    except (RuntimeError, httpx.HTTPError) as exc:
        raise GtfsCatalogueUnavailable() from exc

    cache = get_cache("gtfs_check", get_deployment(request))
    key = hashlib.sha256(f"{url}|{area.wkb_hex}".encode()).hexdigest()
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        with _check_slot():
            result = await run_in_threadpool(quick_check, url, area, feed_id=feed_id)
    except RangesUnsupported as exc:
        raise GtfsCheckedOnAdd() from exc
    except _UNREADABLE as exc:
        raise GtfsFeedUnreadable() from exc
    payload = result.model_dump(mode="json")
    cache.set(key, payload)
    return payload


class GtfsDatasets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    available: bool
    """The deployment has a Mobility Database token; without one, no earlier
    copies are offered."""
    datasets: list[Dataset]


@project_router.get(
    "/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}/datasets",
    response_model=GtfsDatasets,
    responses=rate_limited(),
)
async def gtfs_feed_datasets(
    project_id: UUID,
    request: Request,
    feed_id: str = PathParam(pattern=_FEED_ID_PATTERN),
) -> Any:
    """A catalogue feed's earlier copies, newest first, for a study of an earlier
    year (needs the deployment's Mobility Database token)."""
    deployment = get_deployment(request)
    token = deployment.gtfs.mobilitydatabase_token() if deployment is not None else None
    if token is None:
        return GtfsDatasets(available=False, datasets=[]).model_dump(mode="json")
    _count_check(request)
    cache = get_cache("gtfs_check", deployment)
    key = hashlib.sha256(f"datasets|{feed_id}".encode()).hexdigest()
    cached = cache.get(key)
    if cached is None:
        try:
            found = await run_in_threadpool(_mdb_api.datasets, feed_id, token)
        except (RuntimeError, KeyError, ValueError, httpx.HTTPError, OSError) as exc:
            raise GtfsCatalogueUnavailable() from exc
        cached = GtfsDatasets(available=True, datasets=found).model_dump(mode="json")
        cache.set(key, cached)
    return cached


def _count_check(request: Request) -> None:
    try:
        charge(
            request,
            datetime.now(UTC),
            policy="gtfs-checks",
            limiter=_CHECKS_PER_OWNER,
            key=request_owner_id(request) or "-",
            global_limiter=_CHECKS_GLOBAL,
            global_key="all",
        )
    except RateLimitedError as exc:
        raise RateLimitedProblem(exc.retry_after_s) from exc


class GtfsHours(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str
    end: str
    days: list[DayOfWeek]
    is_default: bool
    """No timetable states hours: the methodology's default ones are used."""


class GtfsDays(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hours: GtfsHours
    default_hours: GtfsHours
    """The methodology's hours, used when no timetable states any."""
    pick: Pick | None
    """The days ghsci picks for the project's timetables when it states none;
    ``per_feed`` follows the order of the draft's timetables. ``None`` with no
    timetable."""


class _Project(NamedTuple):
    """What the GTFS routes read from a project's draft."""

    area: BaseGeometry
    entries: list[dict[str, Any]]
    window: TimeWindow
    days: tuple[DayOfWeek, ...]
    hours: GtfsHours
    default_hours: GtfsHours
    headway_model: Literal["gtfs_kit", "legacy", "legacy_corrected"]
    interpolate: bool
    """Blank stop times interpolated: the project's choice, else its methodology's."""
    routes: RouteFilter
    """The routes the run measures, which the day pick counts too."""
    around: date
    """The anchor of the day pick (``_gtfs_days.anchor``)."""
    link_queries: dict[str, str]
    """The key of each pasted link that has one, by ``feed_id``: put back on its
    URL to read it, never in ``entries`` (whose links have none)."""


async def _project(
    project_id: UUID, request: Request, repo: Any, gate: Any
) -> _Project:
    stored = await gate.run(
        lambda: repo.get_draft(ProjectId(project_id)), label="gtfs:project"
    )
    draft: dict[str, Any] = dict(stored or {})
    area = await _area_of(draft, request)
    entries = [_entry_params(e) for e in (draft.get("sources") or {}).get("gtfs") or []]
    link_queries = await run_in_threadpool(
        get_gtfs_link_keys(request).queries,
        ProjectId(project_id),
        [e.get("fetch") or {} for e in entries],
    )
    # A link saved with its key before keys were kept apart (a server without a
    # ring) is read without it here, like every other.
    entries = [_without_link_key(e) for e in entries]
    first = entries[0] if entries else {}
    policy = resolve_methodology(
        draft.get("methodology") or ProjectConfig.model_fields["methodology"].default
    )
    default = _TIME_WINDOW.validate_python(
        {
            "start": policy.gtfs_default_time_window[0],
            "end": policy.gtfs_default_time_window[1],
        }
        if policy.gtfs_default_time_window
        else "weekday_am_peak"
    )
    try:
        window = _TIME_WINDOW.validate_python(first.get("time_window") or default)
    except ValidationError as exc:
        raise GtfsDaysInvalid() from exc
    days = resolve_service_days(window, tuple(first.get("service_days") or ()) or None)
    start, end = time_window_to_hhmm(window)
    default_start, default_end = time_window_to_hhmm(default)
    year = int(draft.get("target_year") or datetime.now(UTC).year)
    return _Project(
        area=area,
        entries=entries,
        window=window,
        days=days,
        hours=GtfsHours(
            start=start,
            end=end,
            days=list(days),
            is_default=first.get("time_window") is None,
        ),
        default_hours=GtfsHours(
            start=default_start,
            end=default_end,
            days=list(resolve_service_days(default, None)),
            is_default=True,
        ),
        headway_model=policy.gtfs_headway_model,
        interpolate=bool(
            policy.gtfs_interpolate_stop_times
            if first.get("interpolate_stop_times") is None
            else first["interpolate_stop_times"]
        ),
        routes=RouteFilter.of(
            route_types=first.get("route_types"),
            agency_ids=first.get("agency_ids"),
            headway_model=policy.gtfs_headway_model,
            extended_route_types=policy.gtfs_extended_route_types,
        ),
        around=anchor(year, (area.bounds[1] + area.bounds[3]) / 2),
        link_queries=link_queries,
    )


def _without_link_key(entry: dict[str, Any]) -> dict[str, Any]:
    fetch = entry.get("fetch")
    if not isinstance(fetch, dict) or not isinstance(fetch.get("url"), str):
        return entry
    url, query = split_link(fetch["url"])
    return entry if query is None else {**entry, "fetch": {**fetch, "url": url}}


@project_router.get(
    "/{project_id}/gtfs/days",
    response_model=GtfsDays,
    responses={**problem_responses(409, 422), **rate_limited()},
)
async def gtfs_days(
    project_id: UUID,
    request: Request,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
) -> Any:
    """The hours and the days the draft's timetables are measured in, picked from
    their calendars as the loader picks them (a fetched feed is read with range
    requests, ``stop_times`` never)."""
    _count_check(request)
    project = await _project(project_id, request, repo, gate)
    if not project.entries:
        return GtfsDays(
            hours=project.hours, default_hours=project.default_hours, pick=None
        ).model_dump(mode="json")

    try:
        with _check_slot():
            profiles = await run_in_threadpool(
                _profiles,
                project.entries,
                request,
                project.around,
                project.routes,
                project.link_queries,
            )
    except _UNREADABLE as exc:
        raise GtfsFeedUnreadable() from exc
    known = [p for p in profiles if p is not None]
    pick = pick_days(known, project.days, project.around)
    if pick.per_feed is not None:
        # A feed that could not be read (a Transitland one) has no days of its own.
        own = iter(pick.per_feed)
        pick = pick.model_copy(
            update={"per_feed": [None if p is None else next(own) for p in profiles]}
        )
    return GtfsDays(
        hours=project.hours, default_hours=project.default_hours, pick=pick
    ).model_dump(mode="json")


# --- Download on Add, and the full check ----------------------------------------
#
# ponytail: an in-process registry, safe because the API runs as one uvicorn
# process (Dockerfile). Progress is lost on a restart; a client that polls a
# forgotten id gets 404 and starts again, and the feed and its check come back
# from the caches.


class _DownloadOwner(NamedTuple):
    """Whose a download is, and what it fetches."""

    owner: str
    project_id: UUID
    file_id: str
    """The download id less the check's inputs."""
    link: str | None
    """For a pasted link, a digest of what it is fetched from."""


_DOWNLOADS: dict[str, GtfsDownload] = {}
_DOWNLOAD_OWNERS: dict[str, _DownloadOwner] = {}
_DOWNLOAD_POOL: ThreadPoolExecutor | None = None
_STOPPING = threading.Event()
# The full check runs the loader on the feed's area cut: one at a time.
_FULL_CHECK_SLOT = threading.Lock()
_DOWNLOADS_PER_OWNER = RequestRateLimiter(max_requests=30, window_s=3600)
_DOWNLOADS_GLOBAL = RequestRateLimiter(max_requests=300, window_s=3600)
_LINKS_PER_OWNER = RequestRateLimiter(max_requests=10, window_s=3600)
# A download's whole time, and each of its reads: a server that trickles cannot
# hold one of the two download threads for long. A national catalogue feed is up
# to 2 GiB; a pasted link is a city's, and has the deployment's link deadline
# (``gtfs.link_download_deadline_s``), the one a run's download of it has too.
_CATALOGUE_DEADLINE_S = 1800.0
_READ_TIMEOUT_S = 60.0
# Finished downloads kept for polling; older ones are forgotten (404, start again).
_KEPT_DOWNLOADS = 256


class GtfsDownloadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["mobilitydatabase", "url"]
    feed_id: str = Field(pattern=_FEED_ID_PATTERN)
    dataset_id: str | None = None
    """The copy the row's check confirmed; ``None`` downloads the latest."""
    url: str | None = None
    """A pasted link (``provider="url"``): as the project keeps it, and the
    project's kept key is put back; or as pasted, with its key in it."""


class GtfsDownloadStarted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str


class GtfsDownload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: Literal["queued", "downloading", "checking", "ready", "failed"]
    done_bytes: int = 0
    total_bytes: int | None = None
    feed: FullCheck | None = None
    problem: str | None = None
    """The error code when ``failed`` (``error.{code}`` in the app's messages)."""


@project_router.post(
    "/{project_id}/gtfs/downloads",
    status_code=202,
    response_model=GtfsDownloadStarted,
    responses={**problem_responses(409, 422), **rate_limited(202)},
)
async def start_gtfs_download(
    project_id: UUID,
    body: GtfsDownloadBody,
    request: Request,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
) -> Any:
    """Download a catalogue feed, or a pasted link, and check it in the background;
    poll the id. Starting the same feed again returns the same id."""
    owner = request_owner_id(request) or "-"
    # The link as the project keeps it, and its key: the one pasted with it, or
    # the one the project keeps for it.
    url, link_query = split_link(body.url) if body.url is not None else (None, None)
    try:
        spec = GtfsFetchSpec(
            provider=body.provider,
            feed_id=body.feed_id,
            dataset_id=body.dataset_id,
            url=url,
            timeout_s=_READ_TIMEOUT_S,
        )
    except ValueError as exc:
        raise (
            GtfsLinkRefused() if body.provider == "url" else GtfsFeedUnreadable()
        ) from exc
    # A project's pinned feed is checked from its pinned copy, served from the
    # cache and held to the pin: a download afresh would replace that copy in the
    # cache slot the run reads, and the next run would find another file. So is
    # a link another project of the same owner pins (a copied project shares its
    # slot): read from the cache, never replaced. Any other link is downloaded
    # afresh, so nobody learns from the cache what someone else fetched. A link
    # another owner's project pins is this owner's slot's, as for the run
    # (``GtfsLoader._download_fetched``): never that owner's copy, never over it.
    pins, mine = await run_in_threadpool(_pins_of, request, spec, project_id)
    own = next((p for p in mine if p.project_id == str(project_id)), None)
    cache_scope: str | None = None
    if spec.provider == "url" and not mine:
        spec = spec.model_copy(update={"force_refetch": True})
    if spec.provider == "url" and len(pins) > len(mine):
        cache_scope = link_cache_scope(request_owner_id(request))
    pinned_sha256 = None if own is None else own.identity_sha256
    link: str | None = None
    if spec.provider == "url" and spec.url is not None:
        if link_query is None:
            link_query = await run_in_threadpool(
                get_gtfs_link_keys(request).query,
                ProjectId(project_id),
                spec.feed_id,
                spec.url,
            )
        link = hashlib.sha256(with_query(spec.url, link_query).encode()).hexdigest()
    file_id = hashlib.sha256(
        f"{owner}|{project_id}|{spec.provider}|{spec.feed_id}|{spec.dataset_id}|"
        f"{link or spec.url}".encode()
    ).hexdigest()[:32]
    project = await _project(project_id, request, repo, gate)
    # The check depends on the project's days, hours and filters too: once they
    # change, the same file is checked again (from the cache: no download).
    download_id = hashlib.sha256(
        f"{file_id}|{_check_inputs(project)}".encode()
    ).hexdigest()[:32]
    # Reported whether or not this request is charged: starting a feed that is
    # already downloading costs nothing, and says what is left all the same.
    report_quota(request, "gtfs-downloads", _DOWNLOADS_PER_OWNER, owner)
    report_quota(request, "gtfs-downloads-all", _DOWNLOADS_GLOBAL, "all", shared=True)
    if body.provider == "url":
        report_quota(request, "gtfs-links", _LINKS_PER_OWNER, owner)
    current = _DOWNLOADS.get(download_id)
    if current is not None and current.state != "failed":
        return {"id": download_id}
    # This owner's downloads that went through: one of the same file is not
    # counted again (a check after the days change reads it from the cache).
    had = [
        owned
        for key, owned in _DOWNLOAD_OWNERS.items()
        if owned.owner == owner and _DOWNLOADS[key].state != "failed"
    ]
    # A link downloaded afresh (force_refetch) counts every time; a pinned one,
    # read from the cache, is no new link.
    new_link = link is not None and spec.force_refetch
    if new_link or not any(owned.file_id == file_id for owned in had):
        try:
            _DOWNLOADS_PER_OWNER.record(owner, datetime.now(UTC))
            _DOWNLOADS_GLOBAL.record("all", datetime.now(UTC))
            if new_link:
                _LINKS_PER_OWNER.record(owner, datetime.now(UTC))
        except RateLimitedError as exc:
            raise RateLimitedProblem(exc.retry_after_s) from exc
    _forget_finished()
    _DOWNLOADS[download_id] = GtfsDownload(state="queued")
    _DOWNLOAD_OWNERS[download_id] = _DownloadOwner(owner, project_id, file_id, link)
    _download_pool().submit(
        _download,
        download_id,
        spec,
        project,
        request,
        link_query,
        pinned_sha256,
        cache_scope,
    )
    return {"id": download_id}


def _pins_of(
    request: Request, spec: GtfsFetchSpec, project_id: UUID
) -> tuple[list[ProjectSourcePin], list[ProjectSourcePin]]:
    """Every project's pin of the feed ``spec`` names, and those of projects
    with ``project_id``'s owner (none without a control plane)."""
    catalog: CacheCatalogRepository | None = getattr(
        get_control_plane(request), "cache_catalog", None
    )
    if catalog is None:
        return [], []
    selector = feed_source(spec.model_dump()).selector
    return (
        catalog.list_pins_of_source("gtfs", selector),
        catalog.list_pins_of_source("gtfs", selector, owner_of=str(project_id)),
    )


def _check_inputs(project: _Project) -> str:
    """What a full check reads from the project, as one string."""
    return json.dumps(
        [
            project.area.wkb_hex,
            project.entries,
            project.window,
            project.days,
            project.headway_model,
            project.interpolate,
            project.routes.key(),
            project.around,
        ],
        sort_keys=True,
        default=str,
    )


@project_router.get(
    "/{project_id}/gtfs/downloads/{download_id}", response_model=GtfsDownload
)
async def gtfs_download(
    project_id: UUID,
    request: Request,
    download_id: str = PathParam(pattern=r"^[0-9a-f]{32}$"),
) -> Any:
    """Where a download stands; ``feed`` once it is checked."""
    current = _DOWNLOADS.get(download_id)
    owned = _DOWNLOAD_OWNERS.get(download_id)
    if (
        current is None
        or owned is None
        or (owned.owner, owned.project_id)
        != (request_owner_id(request) or "-", project_id)
    ):
        raise NotFoundError(
            "No such download: start it again.", context={"download_id": download_id}
        )
    return current.model_dump(mode="json")


def _forget_finished() -> None:
    """Keep at most ``_KEPT_DOWNLOADS``: the oldest finished ones go first."""
    finished = [k for k, d in _DOWNLOADS.items() if d.state in ("ready", "failed")]
    for key in finished[: max(0, len(_DOWNLOADS) + 1 - _KEPT_DOWNLOADS)]:
        _DOWNLOADS.pop(key, None)
        _DOWNLOAD_OWNERS.pop(key, None)


def _download_pool() -> ThreadPoolExecutor:
    global _DOWNLOAD_POOL
    if _DOWNLOAD_POOL is None:
        _STOPPING.clear()
        _DOWNLOAD_POOL = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="gtfs-download"
        )
    return _DOWNLOAD_POOL


def stop_downloads() -> None:
    """Stop the download threads (the app's shutdown): queued ones never start,
    running ones stop at their next megabyte."""
    global _DOWNLOAD_POOL
    pool, _DOWNLOAD_POOL = _DOWNLOAD_POOL, None
    if pool is not None:
        _STOPPING.set()
        pool.shutdown(wait=False, cancel_futures=True)


def _download(
    download_id: str,
    spec: GtfsFetchSpec,
    project: _Project,
    request: Request,
    link_query: str | None = None,
    pinned_sha256: str | None = None,
    cache_scope: str | None = None,
) -> None:
    """The download and its check, on a download thread. ``link_query`` is a
    link's key, put back on its URL by the fetch alone: nothing here logs it.
    ``pinned_sha256`` is the project's pinned copy, the only one checked;
    ``cache_scope`` a cache slot apart from another owner's pinned copy."""
    current = _DOWNLOADS[download_id]

    def progress(done: int, total: int | None) -> None:
        current.state, current.done_bytes, current.total_bytes = (
            "downloading",
            done,
            total,
        )

    deployment = get_deployment(request)
    gtfs = deployment.gtfs if deployment is not None else GtfsSettings()
    try:
        with bind_download_progress(progress), bind_abort_check(_STOPPING.is_set):
            path = _gtfs_fetch.fetch_feed(
                spec,
                _gtfs_cache_dir(request),
                link_query=link_query,
                cache_catalog_path=default_control_db_path(deployment)
                if deployment is not None
                else None,
                cache_enabled=deployment.cache.enabled if deployment else True,
                deadline_s=gtfs.link_download_deadline_s
                if spec.provider == "url"
                else _CATALOGUE_DEADLINE_S,
                expected_sha256=pinned_sha256,
                cache_scope=cache_scope,
            )
        current.state = "checking"
        with _FULL_CHECK_SLOT:
            current.feed = _checked(path, spec, project, request)
        current.state = "ready"
    except Exception as exc:  # every failure is the card's, never the server's
        _LOG.warning("GTFS download %s failed", spec.feed_id, exc_info=True)
        current.problem = (
            getattr(exc, "error_code", None)
            or getattr(exc, "problem_code", None)
            or (
                "gtfs_link_refused"
                if isinstance(exc, PublicFetchRefused) and spec.provider == "url"
                else "gtfs_feed_unreadable"
            )
        )
        current.state = "failed"


def _checked(
    path: Path, spec: GtfsFetchSpec, project: _Project, request: Request
) -> FullCheck:
    """The feed's full check, on the days the project will use for it: the
    days its timetable states (shared with the others, or its own); else, for a
    copy the saved draft does not list yet, the days they all state; else the
    pick among the timetables that state none and this one. Days the hours do
    not measure fail it (``GtfsDaysInvalid``), as they fail the run."""
    check_feed_zip(path)
    cache = get_cache("gtfs_check", get_deployment(request))
    with path.open("rb") as fh:
        sha256 = hashlib.file_digest(fh, "sha256").hexdigest()
    mine = feed_profile(path, project.around, project.routes)
    stated = days_of_entries(project.entries, project.around.year)
    own = _own_days(spec, project.entries)
    if own is not None:
        days: FeedDates | None = own
    elif "representative_date" in stated:
        days = FeedDates(
            representative_date=stated["representative_date"],
            date_range=stated.get("date_range"),
        )
    else:
        auto = [e for e in project.entries if not e.get("representative_date")]
        others = [
            p
            for p in _profiles(
                auto, request, project.around, project.routes, project.link_queries
            )
            if p is not None
        ]
        pick = pick_days([*others, mine], project.days, project.around)
        days = pick.shared or (pick.per_feed or [None])[-1]
    first = project.entries[0] if project.entries else {}
    try:
        params = _loader_params(path, project, first, days)
    except ValidationError as exc:
        raise GtfsDaysInvalid() from exc
    key = hashlib.sha256(
        f"full|{sha256}|{spec.dataset_id}|{project.area.wkb_hex}|"
        f"{params.model_dump_json() if params else None}".encode()
    ).hexdigest()
    cached = cache.get(key)
    if cached is not None:
        return FullCheck.model_validate(cached)
    result = full_check(path, project.area, params, dataset_id=spec.dataset_id)
    cache.set(key, result.model_dump(mode="json"))
    return result


def _own_days(spec: GtfsFetchSpec, entries: list[dict[str, Any]]) -> FeedDates | None:
    """The days the project's timetable for this feed and copy states, if any
    (the first one listed, when it is listed twice)."""
    copy = (spec.provider, spec.feed_id, spec.dataset_id, spec.url)
    for entry in entries:
        fetch = entry.get("fetch") or {}
        if (
            fetch.get("provider"),
            fetch.get("feed_id"),
            fetch.get("dataset_id"),
            fetch.get("url"),
        ) != copy:
            continue
        if not entry.get("representative_date"):
            return None
        try:
            return FeedDates(
                representative_date=entry["representative_date"],
                date_range=entry.get("date_range"),
            )
        except ValidationError as exc:
            raise GtfsDaysInvalid() from exc
    return None


def _loader_params(
    path: Path, project: _Project, first: dict[str, Any], days: FeedDates | None
) -> GtfsLoaderParams | None:
    """The loader's params of the full check: this feed on ``days``, with the
    project's hours and filters; None when it runs on none of the days."""
    if days is None:
        return None
    return GtfsLoaderParams(
        feature_type_id="check",
        feed_paths=[str(path)],
        time_window=project.window,
        service_days=first.get("service_days"),
        route_types=first.get("route_types"),
        agency_ids=first.get("agency_ids"),
        interpolate_stop_times=project.interpolate,
        legacy_no_direction_split=bool(first.get("legacy_no_direction_split")),
        headway_model=project.headway_model,
        extended_route_types="base_mode" if project.routes.base_mode else "as_is",
        **days.model_dump(),
    )


_TIME_WINDOW: TypeAdapter[TimeWindow] = TypeAdapter(TimeWindow)


def _entry_params(entry: dict[str, Any]) -> dict[str, Any]:
    try:
        return dict(
            resolve_source_selection(SourceSelection.model_validate(entry)).params
        )
    except (ValueError, LookupError):
        return dict(entry.get("params") or {})


def _profiles(
    entries: list[dict[str, Any]],
    request: Request,
    around: date,
    routes: RouteFilter,
    link_queries: dict[str, str],
) -> list[dict[date, int] | None]:
    """Each timetable's trips per date, four read at once (a catalogue feed or a
    link, with range requests); ``None`` for one that
    cannot be read here: without a key (Transitland), not in time, not at all, or
    with calendars too large to read with range requests. Each fails on its own.
    A link is read with its key (``link_queries``) put back."""
    # One deadline for the request, whatever the number of timetables.
    deadline = time.monotonic() + _DAYS_DEADLINE_S
    cache = get_cache("gtfs_check", get_deployment(request))

    def read(entry: dict[str, Any]) -> dict[str, int] | None:
        if entry.get("source_path"):
            path = _checked_source_path(str(entry["source_path"]), request)
            return _iso_days(feed_profile(Path(path), around, routes))
        fetch = entry.get("fetch") or {}
        spec = GtfsFetchSpec.model_validate(
            {k: fetch.get(k) for k in ("provider", "feed_id", "dataset_id", "url")}
        )
        if spec.provider == "transitland":
            return None
        url = _gtfs_fetch.download_url_for(
            spec,
            api_key=None,
            cache_dir=_gtfs_cache_dir(request),
            transport=None,
            link_query=link_queries.get(spec.feed_id)
            if spec.provider == "url"
            else None,
        )
        key = hashlib.sha256(f"days|{url}|{around}|{routes.key()}".encode()).hexdigest()
        cached = cache.get(key)
        if cached is None:
            remote = RangeFile(url, deadline=deadline)
            with zipfile.ZipFile(remote) as zf:
                members = zf.infolist()
                check_feed_members(members)
                if is_zip_of_feeds(members) or any(
                    m.compress_size > _MAX_MEMBER_BYTES
                    for m in members
                    if m.filename.rsplit("/", 1)[-1]
                    in (
                        "trips.txt",
                        "calendar.txt",
                        "calendar_dates.txt",
                        "routes.txt",
                        "agency.txt",
                    )
                ):
                    return None  # read once the timetable is added
                cached = _iso_days(service_profile(zf, around, routes=routes))
            cache.set(key, cached)
        return dict(cached)

    def one(entry: dict[str, Any]) -> dict[date, int] | None:
        try:
            found = read(entry)
        except _UNREADABLE:
            _LOG.info("GTFS days: a timetable could not be read", exc_info=True)
            return None
        return (
            None
            if found is None
            else {date.fromisoformat(d): n for d, n in found.items()}
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(one, entries))


__all__ = ["project_router"]
