"""GTFS helper endpoints.

These endpoints are read-only/project-draft helpers for the settings UI. They do
not persist configuration and do not replace strict apply-time loader validation.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import gettempdir
from typing import Any, Literal, NamedTuple
from uuid import UUID

import httpx
from fastapi import APIRouter, Query, Request
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry

from ghsci.api.auth_dependencies import request_owner_id
from ghsci.api.auth_errors import RateLimitedProblem
from ghsci.api.dependencies import DbGateDep, ProjectConfigRepoDep
from ghsci.api.errors import (
    GtfsBusy,
    GtfsCatalogueUnavailable,
    GtfsFeedUnreadable,
    GtfsNoStudyArea,
    _problem,
)
from ghsci.api.region_service import RegionPreviewRequest, preview_region
from ghsci.auth.errors import RateLimitedError
from ghsci.auth.ratelimit import RequestRateLimiter
from ghsci.bundled_data import example_asset_paths, resolve_source_locator
from ghsci.caching import get_cache
from ghsci.catalog.resolution import resolve_source_selection
from ghsci.indicators._abort import bind_abort_check
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders._download import (
    PublicFetchRefused,
    RangeFile,
    bind_download_progress,
)
from ghsci.loaders.builtins import _gtfs_fetch
from ghsci.loaders.builtins._gtfs_check import (
    FullCheck,
    QuickCheck,
    full_check,
    quick_check,
)
from ghsci.loaders.builtins._gtfs_days import (
    FeedDates,
    Pick,
    anchor,
    days_of_entries,
    pick_days,
    service_profile,
)
from ghsci.loaders.builtins._gtfs_fetch import (
    Candidate,
    GtfsApiKeyMissing,
    GtfsFeedCandidate,
    GtfsFetchSpec,
    GtfsProvider,
    check_feed_zip,
)
from ghsci.loaders.builtins._gtfs_preflight import (
    GtfsPreflightRequest,
    GtfsPreflightResult,
    GtfsPreflightSummary,
    preflight_gtfs_feed,
)
from ghsci.loaders.builtins.gtfs import GtfsLoaderParams
from ghsci.loaders.taxonomies.gtfs_vocab import (
    DayOfWeek,
    RouteType,
    TimeWindow,
    resolve_service_days,
    time_window_to_hhmm,
)
from ghsci.settings import SourceSelection
from ghsci.settings.project_config import ProjectConfig
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import default_control_db_path
from ghsci.uploads import user_uploads_root

_LOG = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/gtfs", tags=["gtfs"])
project_router = APIRouter(prefix="/api/v1/projects", tags=["gtfs"])

# Verifying one candidate is a tens-of-MB download plus a pandas parse (3.4s +
# 6.5s for the largest Rome feed), and the loop ran that once per survivor behind
# a spinner with no progress.
#
# Measured end to end on real feeds with a cold cache:
#   Valencia, 10 survivors — 17.5s -> 6.5s  (2.7x)
#   Rome,      3 survivors — 18.5s -> 13.7s (1.35x)
#
# The gap between those two is the GIL, and it is the honest ceiling here: the
# downloads overlap fully, the pandas parse does not. Rome is one 6.5s parse plus
# noise, so it stays bounded by that parse no matter how many workers there are
# (its summed parse time went 6.4s -> 11.8s under the pool — pure contention).
# Escaping that means processes and a pickled frame per candidate, which is not a
# trade worth making for a settings-page helper.
#
# Capped rather than unbounded: the candidates all come from ONE bbox and are
# often hosted by the same aggregator, so a fan-out of 30 parallel 40 MB pulls is
# a burst that host has no reason to absorb.
_VERIFY_WORKERS = 6


class GtfsPreflightBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_path: str | None = None
    fetch: dict[str, Any] | None = None
    representative_date: str
    time_window: TimeWindow = "weekday_am_peak"
    date_range: tuple[str, str] | None = None
    service_days: tuple[DayOfWeek, ...] | None = None
    route_types: list[RouteType] | None = None
    agency_ids: list[str] | None = None
    interpolate_stop_times: bool = False
    bbox: tuple[float, float, float, float] | None = None


class GtfsVerifiedDiscoveryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bbox: tuple[float, float, float, float]
    representative_date: str
    time_window: TimeWindow = "weekday_am_peak"
    date_range: tuple[str, str] | None = None
    service_days: tuple[DayOfWeek, ...] | None = None
    country_code: str | None = None
    route_types: list[RouteType] | None = None
    agency_ids: list[str] | None = None
    interpolate_stop_times: bool = False


class GtfsVerifiedCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    provider: GtfsProvider
    name: str
    operator: str | None = None
    location: str | None = None
    bbox: tuple[float, float, float, float] | None = None
    license: str | None = None
    download_url: str | None = None
    match_quality: str = "verified"
    rejection_reason: str | None = None
    preflight: GtfsPreflightResult


class GtfsRejectedCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    provider: GtfsProvider
    name: str
    operator: str | None = None
    location: str | None = None
    rejection_reason: str


class GtfsVerifiedDiscoveryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: GtfsProvider
    feeds: list[GtfsVerifiedCandidate]
    rejected_count: int = 0
    rejection_reasons: dict[str, int] = {}
    rejected: list[GtfsRejectedCandidate] = []


@router.post("/preflight", response_model=GtfsPreflightResult)
def preflight_gtfs(body: GtfsPreflightBody, request: Request) -> Any:
    """Check whether a GTFS feed is usable by GHSCI for a date/window."""

    if bool(body.source_path) == bool(body.fetch):
        return _problem(
            request,
            status=400,
            code="invalid_gtfs_preflight_target",
            title="Invalid GTFS preflight target",
            detail="Provide exactly one of source_path or fetch.",
        )

    try:
        source_path = (
            _checked_source_path(body.source_path, request)
            if body.source_path
            else str(_fetch_preflight_feed(body.fetch, request))
        )
        result = preflight_gtfs_feed(
            GtfsPreflightRequest(
                source_path=source_path,
                representative_date=body.representative_date,
                time_window=body.time_window,
                date_range=body.date_range,
                service_days=body.service_days,
                route_types=body.route_types,
                agency_ids=body.agency_ids,
                interpolate_stop_times=body.interpolate_stop_times,
                bbox=body.bbox,
            )
        )
    except GtfsApiKeyMissing as exc:
        return _problem(
            request,
            status=422,
            code="gtfs_provider_unavailable",
            title="Provider needs a key",
            detail=str(exc),
        )
    except ValueError as exc:
        return _problem(
            request,
            status=400,
            code="invalid_gtfs_preflight_request",
            title="Invalid GTFS preflight request",
            detail=str(exc),
        )
    except RuntimeError:
        return _problem(
            request,
            status=502,
            code="gtfs_preflight_fetch_failed",
            title="GTFS feed fetch failed",
            detail="The selected feed could not be downloaded for preflight.",
        )

    return result.model_dump(mode="json")


@router.post("/discover-verified", response_model=GtfsVerifiedDiscoveryResponse)
def discover_verified_gtfs(body: GtfsVerifiedDiscoveryBody, request: Request) -> Any:
    """Find GTFS candidates and only return feeds proven usable for this AOI."""

    try:
        candidates = _gtfs_fetch.discover_feeds(
            body.bbox, cache_dir=_gtfs_cache_dir(request)
        )
        response = _verify_candidates(candidates, body, request)
    except GtfsApiKeyMissing as exc:
        return _problem(
            request,
            status=422,
            code="gtfs_provider_unavailable",
            title="Provider needs a key",
            detail=str(exc),
        )
    except RuntimeError:
        return _problem(
            request,
            status=502,
            code="gtfs_discovery_failed",
            title="GTFS feed discovery failed",
            detail="GTFS feed discovery failed for the selected provider.",
        )

    return response.model_dump(mode="json")


def _checked_source_path(source_path: str, request: Request) -> str:
    # ``package://`` bundled-asset locator → absolute path (else unchanged);
    # a malformed locator raises ValueError → 400, same as any bad path.
    source_path = str(resolve_source_locator(source_path))
    deployment = getattr(request.app.state, "deployment", None)
    uploads_dir = getattr(getattr(deployment, "storage", None), "uploads_dir", None)
    if uploads_dir is None:
        return source_path
    # Per-user root (§6.1): a path copied from another user resolves outside
    # this root and is refused, exactly like any path outside the sandbox.
    root = Path(user_uploads_root(uploads_dir, request_owner_id(request))).resolve()
    path = Path(source_path).resolve()
    # Same exact-file allowlist as the apply path (source_canonicalization):
    # the bundled example feed lives outside uploads_dir by design; without
    # this, preflight rejects a feed the apply accepts.
    if path in example_asset_paths():
        return str(path)
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("source_path must point to an uploaded GTFS file.") from exc
    return str(path)


def _fetch_preflight_feed(fetch: dict[str, Any] | None, request: Request) -> Path:
    if fetch is None:
        raise ValueError("fetch is required when source_path is omitted")
    # Only the feed's identity comes from the client. The URL is the server's
    # catalogue lookup, and cache refresh and timeouts are server policy.
    spec = GtfsFetchSpec.model_validate(
        {k: fetch.get(k) for k in ("provider", "feed_id")}
    )
    return _gtfs_fetch.fetch_feed(
        spec, _gtfs_cache_dir(request), api_key=_gtfs_api_key(request)
    )


def _gtfs_cache_dir(request: Request) -> Path:
    deployment = getattr(request.app.state, "deployment", None)
    if deployment is not None:
        return Path(deployment.cache.dir_for("gtfs"))
    return Path(gettempdir()) / "ghsci-gtfs-preflight-cache"


def _gtfs_api_key(request: Request) -> str | None:
    # All GTFS config flows through DeploymentConfig.gtfs — pydantic-settings reads
    # GHSCI_GTFS__TRANSITLAND_API_KEY into the typed field; no os.environ reach-in.
    deployment = getattr(request.app.state, "deployment", None)
    return deployment.gtfs.transitland_key() if deployment is not None else None


def _verify_candidates(
    candidates: list[GtfsFeedCandidate],
    body: GtfsVerifiedDiscoveryBody,
    request: Request,
) -> GtfsVerifiedDiscoveryResponse:
    verified: list[GtfsVerifiedCandidate] = []
    rejected: list[GtfsRejectedCandidate] = []

    # Settle the metadata filter first: it is pure and free, and it is what keeps
    # a 29-candidate bbox down to the handful actually worth a download.
    downloadable: list[GtfsFeedCandidate] = []
    for candidate in candidates:
        rejection_reason = _candidate_metadata_rejection(
            candidate, body.bbox, body.country_code
        )
        if rejection_reason:
            rejected.append(_rejected_candidate(candidate, rejection_reason))
        else:
            downloadable.append(candidate)

    if downloadable:
        with ThreadPoolExecutor(
            max_workers=min(_VERIFY_WORKERS, len(downloadable)),
            thread_name_prefix="gtfs-verify",
        ) as pool:
            # ``map``, not ``as_completed``: it yields in INPUT order, so the
            # rejected list — and the ``[:50]`` slice the response carries — stay
            # deterministic instead of reordering with the network.
            outcomes = list(
                pool.map(lambda c: _verify_one(c, body, request), downloadable)
            )
        for candidate, outcome in zip(downloadable, outcomes, strict=True):
            if isinstance(outcome, str):
                rejected.append(_rejected_candidate(candidate, outcome))
            else:
                verified.append(
                    _verified_candidate(candidate, outcome, body.country_code)
                )

    verified.sort(key=_verified_sort_key)
    return GtfsVerifiedDiscoveryResponse(
        provider="mobilitydatabase",
        feeds=verified,
        rejected_count=len(rejected),
        rejection_reasons=_rejection_counts(rejected),
        rejected=rejected[:50],
    )


def _verify_one(
    candidate: GtfsFeedCandidate,
    body: GtfsVerifiedDiscoveryBody,
    request: Request,
) -> GtfsPreflightResult | str:
    """One candidate's preflight, or the reason it is rejected.

    Runs on a pool thread. Both halves are safe there: ``fetch_feed`` is network
    (and serialises same-feed fetches through its own ``single_flight`` lock),
    ``preflight_gtfs_feed`` is pure pandas over a per-call frame, and neither
    touches module state.

    ``GtfsApiKeyMissing`` / ``ValueError`` propagate deliberately. They describe
    the REQUEST, not this candidate, so they must fail the whole search (422/400)
    rather than turn into "every feed was rejected". ``GtfsApiKeyMissing``
    subclasses ``RuntimeError``, so it has to be re-raised ahead of the download
    handler below.
    """
    try:
        source_path = _gtfs_fetch.fetch_feed(
            GtfsFetchSpec(provider=candidate.provider, feed_id=candidate.id),
            _gtfs_cache_dir(request),
            api_key=_gtfs_api_key(request),
        )
        preflight = preflight_gtfs_feed(
            GtfsPreflightRequest(
                source_path=str(source_path),
                representative_date=body.representative_date,
                time_window=body.time_window,
                date_range=body.date_range,
                service_days=body.service_days,
                route_types=body.route_types,
                agency_ids=body.agency_ids,
                interpolate_stop_times=body.interpolate_stop_times,
                bbox=body.bbox,
            )
        )
    except (GtfsApiKeyMissing, ValueError):
        raise
    except RuntimeError:
        return "download failed"
    if preflight.status == "error":
        return preflight.errors[0] if preflight.errors else "preflight failed"
    return preflight


def _candidate_metadata_rejection(
    candidate: GtfsFeedCandidate,
    aoi_bbox: tuple[float, float, float, float],
    country_code: str | None,
) -> str | None:
    if candidate.bbox is None:
        return None
    west, south, east, north = candidate.bbox
    if (
        west < -180
        or east > 180
        or south < -90
        or north > 90
        or west >= east
        or south >= north
    ):
        return "provider bbox is invalid"
    width = east - west
    height = north - south
    if _bbox_touches_origin(candidate.bbox) and (width > 5 or height > 5):
        return "provider bbox appears malformed"
    candidate_country = _candidate_country(candidate)
    if (
        country_code
        and candidate_country
        and candidate_country != country_code.upper()
        and (width > 5 or height > 5)
    ):
        return "provider country and bbox are weak matches"
    aoi_w, aoi_s, aoi_e, aoi_n = aoi_bbox
    aoi_width = max(aoi_e - aoi_w, 0.01)
    aoi_height = max(aoi_n - aoi_s, 0.01)
    if width > max(10.0, aoi_width * 80) or height > max(10.0, aoi_height * 80):
        if country_code is None or candidate_country != country_code.upper():
            return "provider bbox is too broad for this region"
    return None


def _bbox_touches_origin(bbox: tuple[float, float, float, float]) -> bool:
    west, south, _east, _north = bbox
    return abs(west) < 0.000001 or abs(south) < 0.000001


def _candidate_country(candidate: GtfsFeedCandidate) -> str | None:
    if not candidate.location:
        return None
    last = candidate.location.split("·")[-1].strip().upper()
    return last if len(last) == 2 and last.isalpha() else None


def _verified_candidate(
    candidate: GtfsFeedCandidate,
    preflight: GtfsPreflightResult,
    country_code: str | None,
) -> GtfsVerifiedCandidate:
    match_quality = "verified"
    candidate_country = _candidate_country(candidate)
    if country_code and candidate_country and candidate_country != country_code.upper():
        match_quality = "weak_metadata"
    return GtfsVerifiedCandidate(
        id=candidate.id,
        provider=candidate.provider,
        name=candidate.name,
        operator=candidate.operator,
        location=candidate.location,
        bbox=candidate.bbox,
        license=candidate.license,
        download_url=candidate.download_url,
        match_quality=match_quality,
        preflight=preflight,
    )


def _rejected_candidate(
    candidate: GtfsFeedCandidate, reason: str
) -> GtfsRejectedCandidate:
    return GtfsRejectedCandidate(
        id=candidate.id,
        provider=candidate.provider,
        name=candidate.name,
        operator=candidate.operator,
        location=candidate.location,
        rejection_reason=reason,
    )


def _verified_sort_key(candidate: GtfsVerifiedCandidate) -> tuple[int, int, str]:
    summary: GtfsPreflightSummary = candidate.preflight.summary
    weak = 1 if candidate.match_quality == "weak_metadata" else 0
    return (-summary.served_stop_count_in_aoi, weak, candidate.name.lower())


def _rejection_counts(rejected: list[GtfsRejectedCandidate]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for candidate in rejected:
        counts[candidate.rejection_reason] = (
            counts.get(candidate.rejection_reason, 0) + 1
        )
    return counts


# --- Project-scoped: the settings page's list and its per-row checks ---------
#
# The server owns every URL and every geometry: the study area is the project
# draft's region, buffered as the loader buffers it, and a feed is named by its
# catalogue id. Both routes are GETs, so they hold no maintenance lease, and
# each check is bounded (range reads, a deadline, four at a time).

_CHECK_SLOTS = threading.BoundedSemaphore(4)
_CHECKS_PER_OWNER = RequestRateLimiter(max_requests=600, window_s=600)
_CHECKS_GLOBAL = RequestRateLimiter(max_requests=3000, window_s=600)


class GtfsCandidates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    area_bbox: tuple[float, float, float, float]
    feeds: list[Candidate]
    """Feeds whose catalogue box touches the study area (or, with no box, in its
    country), current before expired, best coverage first."""
    wide: list[Candidate]
    """National and international feeds: a box far larger than the area."""


async def _study_area(
    project_id: UUID, request: Request, repo: Any, gate: Any
) -> tuple[BaseGeometry, str | None]:
    """The draft's study area (buffered, as the loader reads it) and country."""
    draft = await gate.run(
        lambda: repo.get_draft(ProjectId(project_id)), label="gtfs:draft"
    )
    return await _area_of(draft, request)


async def _area_of(
    draft: dict[str, Any] | None, request: Request
) -> tuple[BaseGeometry, str | None]:
    region = (draft or {}).get("region")
    if not region:
        raise GtfsNoStudyArea()
    from ghsci.api.routes.regions import _geocoder_from_request

    body = RegionPreviewRequest(region=region, include_geometry=True)
    summary = await run_in_threadpool(
        preview_region,
        body,
        geocoder=_geocoder_from_request(request)
        if body.region.kind == "place"
        else None,
        deployment=getattr(request.app.state, "deployment", None),
        owner_id=request_owner_id(request),
    )
    geometry = summary.buffer_geojson or summary.geometry_geojson
    if geometry is None:
        raise GtfsNoStudyArea()
    country = ((draft or {}).get("country") or {}).get("code") or region.get(
        "country_code"
    )
    return shape(geometry.get("geometry", geometry)), country


@project_router.get("/{project_id}/gtfs/candidates", response_model=GtfsCandidates)
async def gtfs_candidates(
    project_id: UUID,
    request: Request,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
    q: str | None = Query(default=None, max_length=100),
) -> Any:
    """Catalogue feeds for the study area, ranked; no feed is downloaded."""
    area, country = await _study_area(project_id, request, repo, gate)
    try:
        rows = await run_in_threadpool(
            _gtfs_fetch.catalogue_rows, cache_dir=_gtfs_cache_dir(request)
        )
    except (RuntimeError, httpx.HTTPError) as exc:
        raise GtfsCatalogueUnavailable() from exc
    feeds, wide = _gtfs_fetch.rank_candidates(rows, area.bounds, country, q)
    return GtfsCandidates(area_bbox=area.bounds, feeds=feeds, wide=wide).model_dump(
        mode="json"
    )


@project_router.get(
    "/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}",
    response_model=QuickCheck,
)
async def gtfs_feed_check(
    project_id: UUID,
    request: Request,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
    feed_id: str = PathParam(pattern=r"^[A-Za-z0-9][A-Za-z0-9._~-]*$"),
) -> Any:
    """One feed's facts for the study area, read with range requests."""
    _count_check(request)
    area, _country = await _study_area(project_id, request, repo, gate)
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

    cache = get_cache("gtfs_check", getattr(request.app.state, "deployment", None))
    key = hashlib.sha256(f"{url}|{area.wkb_hex}".encode()).hexdigest()
    cached = cache.get(key)
    if cached is not None:
        return cached
    if not _CHECK_SLOTS.acquire(blocking=False):
        raise GtfsBusy()
    try:
        result = await run_in_threadpool(quick_check, url, area, feed_id=feed_id)
    except (PublicFetchRefused, zipfile.BadZipFile, httpx.HTTPError, OSError) as exc:
        raise GtfsFeedUnreadable() from exc
    finally:
        _CHECK_SLOTS.release()
    payload = result.model_dump(mode="json")
    cache.set(key, payload)
    return payload


def _count_check(request: Request) -> None:
    owner = request_owner_id(request) or "-"
    now = datetime.now(UTC)
    try:
        _CHECKS_PER_OWNER.record(owner, now)
        _CHECKS_GLOBAL.record("all", now)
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
    headway_model: Literal["gtfs_kit", "legacy", "legacy_corrected"]
    around: date
    """The anchor of the day pick (``_gtfs_days.anchor``)."""


async def _project(
    project_id: UUID, request: Request, repo: Any, gate: Any
) -> _Project:
    stored = await gate.run(
        lambda: repo.get_draft(ProjectId(project_id)), label="gtfs:project"
    )
    draft: dict[str, Any] = dict(stored or {})
    area, _country = await _area_of(draft, request)
    entries = [_entry_params(e) for e in (draft.get("sources") or {}).get("gtfs") or []]
    first = entries[0] if entries else {}
    policy = resolve_methodology(
        draft.get("methodology") or ProjectConfig.model_fields["methodology"].default
    )
    window: Any = first.get("time_window")
    if window is None and policy.gtfs_default_time_window:
        start, end = policy.gtfs_default_time_window
        window = {"start": start, "end": end}
    window = _TIME_WINDOW.validate_python(window or "weekday_am_peak")
    days = resolve_service_days(window, tuple(first.get("service_days") or ()) or None)
    start, end = time_window_to_hhmm(window)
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
        headway_model=policy.gtfs_headway_model,
        around=anchor(year, (area.bounds[1] + area.bounds[3]) / 2),
    )


@project_router.get("/{project_id}/gtfs/days", response_model=GtfsDays)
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
        return GtfsDays(hours=project.hours, pick=None).model_dump(mode="json")

    if not _CHECK_SLOTS.acquire(blocking=False):
        raise GtfsBusy()
    try:
        profiles = await run_in_threadpool(_profiles, project.entries, request)
    except (PublicFetchRefused, zipfile.BadZipFile, httpx.HTTPError, OSError) as exc:
        raise GtfsFeedUnreadable() from exc
    finally:
        _CHECK_SLOTS.release()
    known = [p for p in profiles if p is not None]
    pick = pick_days(known, project.days, project.around)
    if pick.per_feed is not None:
        # A feed that could not be read (a Transitland one) has no days of its own.
        own = iter(pick.per_feed)
        pick = pick.model_copy(
            update={"per_feed": [None if p is None else next(own) for p in profiles]}
        )
    return GtfsDays(hours=project.hours, pick=pick).model_dump(mode="json")


# --- Download on Add, and the full check ----------------------------------------
#
# ponytail: an in-process registry, safe because the API runs as one uvicorn
# process (Dockerfile). Progress is lost on a restart; a client that polls a
# forgotten id gets 404 and starts again, and the feed and its check come back
# from the caches.

_DOWNLOADS: dict[str, GtfsDownload] = {}
_DOWNLOAD_OWNERS: dict[str, tuple[str, UUID]] = {}
_DOWNLOAD_POOL: ThreadPoolExecutor | None = None
_STOPPING = threading.Event()
# The full check runs the loader on the feed's area cut: one at a time.
_FULL_CHECK_SLOT = threading.Lock()
_DOWNLOADS_PER_OWNER = RequestRateLimiter(max_requests=30, window_s=3600)
_DOWNLOADS_GLOBAL = RequestRateLimiter(max_requests=300, window_s=3600)
# Finished downloads kept for polling; older ones are forgotten (404, start again).
_KEPT_DOWNLOADS = 256


class GtfsDownloadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["mobilitydatabase"]
    feed_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._~-]*$")
    dataset_id: str | None = None
    """The copy the row's check confirmed; ``None`` downloads the latest."""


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
)
async def start_gtfs_download(
    project_id: UUID,
    body: GtfsDownloadBody,
    request: Request,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
) -> Any:
    """Download a catalogue feed and check it in the background; poll the id.
    Starting the same feed again returns the same id."""
    owner = request_owner_id(request) or "-"
    try:
        spec = GtfsFetchSpec(
            provider=body.provider, feed_id=body.feed_id, dataset_id=body.dataset_id
        )
    except ValueError as exc:
        raise GtfsFeedUnreadable() from exc
    download_id = hashlib.sha256(
        f"{owner}|{project_id}|{spec.provider}|{spec.feed_id}|{spec.dataset_id}".encode()
    ).hexdigest()[:32]
    current = _DOWNLOADS.get(download_id)
    if current is not None and current.state != "failed":
        return {"id": download_id}
    try:
        _DOWNLOADS_PER_OWNER.record(owner, datetime.now(UTC))
        _DOWNLOADS_GLOBAL.record("all", datetime.now(UTC))
    except RateLimitedError as exc:
        raise RateLimitedProblem(exc.retry_after_s) from exc
    project = await _project(project_id, request, repo, gate)
    _forget_finished()
    _DOWNLOADS[download_id] = GtfsDownload(state="queued")
    _DOWNLOAD_OWNERS[download_id] = (owner, project_id)
    _download_pool().submit(_download, download_id, spec, project, request)
    return {"id": download_id}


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
    if current is None or _DOWNLOAD_OWNERS.get(download_id) != (
        request_owner_id(request) or "-",
        project_id,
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
    download_id: str, spec: GtfsFetchSpec, project: _Project, request: Request
) -> None:
    current = _DOWNLOADS[download_id]

    def progress(done: int, total: int | None) -> None:
        current.state, current.done_bytes, current.total_bytes = (
            "downloading",
            done,
            total,
        )

    deployment = getattr(request.app.state, "deployment", None)
    try:
        with bind_download_progress(progress), bind_abort_check(_STOPPING.is_set):
            path = _gtfs_fetch.fetch_feed(
                spec,
                _gtfs_cache_dir(request),
                cache_catalog_path=default_control_db_path(deployment)
                if deployment is not None
                else None,
                cache_enabled=deployment.cache.enabled if deployment else True,
            )
        current.state = "checking"
        with _FULL_CHECK_SLOT:
            current.feed = _checked(path, spec, project, request)
        current.state = "ready"
    except Exception as exc:  # every failure is the card's, never the server's
        _LOG.warning("GTFS download %s failed", spec.feed_id, exc_info=True)
        current.problem = getattr(exc, "error_code", None) or "gtfs_feed_unreadable"
        current.state = "failed"


def _checked(
    path: Path, spec: GtfsFetchSpec, project: _Project, request: Request
) -> FullCheck:
    """The feed's full check, on the days the project will use for it: the
    days its timetables state when they all state the same, else the pick
    among the timetables that state none and this one."""
    with zipfile.ZipFile(path) as zf:
        mine = service_profile(zf)
    stated = days_of_entries(project.entries, project.around.year)
    if "representative_date" in stated:
        days: FeedDates | None = FeedDates(
            representative_date=stated["representative_date"],
            date_range=stated.get("date_range"),
        )
    else:
        auto = [e for e in project.entries if not e.get("representative_date")]
        others = [p for p in _profiles(auto, request) if p is not None]
        pick = pick_days([*others, mine], project.days, project.around)
        days = pick.shared or (pick.per_feed or [None])[-1]
    first = project.entries[0] if project.entries else {}
    params = (
        GtfsLoaderParams(
            feature_type_id="check",
            feed_paths=[str(path)],
            time_window=project.window,
            service_days=first.get("service_days"),
            route_types=first.get("route_types"),
            agency_ids=first.get("agency_ids"),
            interpolate_stop_times=bool(first.get("interpolate_stop_times")),
            legacy_no_direction_split=bool(first.get("legacy_no_direction_split")),
            headway_model=project.headway_model,
            **days.model_dump(),
        )
        if days is not None
        else None
    )
    cache = get_cache("gtfs_check", getattr(request.app.state, "deployment", None))
    with path.open("rb") as fh:
        sha256 = hashlib.file_digest(fh, "sha256").hexdigest()
    key = hashlib.sha256(
        f"full|{sha256}|{project.area.wkb_hex}|"
        f"{params.model_dump_json() if params else None}".encode()
    ).hexdigest()
    cached = cache.get(key)
    if cached is not None:
        return FullCheck.model_validate(cached)
    result = full_check(path, project.area, params, dataset_id=spec.dataset_id)
    cache.set(key, result.model_dump(mode="json"))
    return result


_TIME_WINDOW: TypeAdapter[TimeWindow] = TypeAdapter(TimeWindow)


def _entry_params(entry: dict[str, Any]) -> dict[str, Any]:
    try:
        return dict(
            resolve_source_selection(SourceSelection.model_validate(entry)).params
        )
    except (ValueError, LookupError):
        return dict(entry.get("params") or {})


def _profiles(
    entries: list[dict[str, Any]], request: Request
) -> list[dict[date, int] | None]:
    """Each timetable's trips per date, four read at once; ``None`` for one that
    cannot be read without a key (Transitland)."""
    cache = get_cache("gtfs_check", getattr(request.app.state, "deployment", None))

    def one(entry: dict[str, Any]) -> dict[date, int] | None:
        if entry.get("source_path"):
            path = _checked_source_path(str(entry["source_path"]), request)
            check_feed_zip(Path(path))
            with zipfile.ZipFile(path) as zf:
                return service_profile(zf)
        spec = GtfsFetchSpec.model_validate(
            {
                k: (entry.get("fetch") or {}).get(k)
                for k in ("provider", "feed_id", "dataset_id")
            }
        )
        if spec.provider != "mobilitydatabase":
            return None
        url = _gtfs_fetch.download_url_for(
            spec, api_key=None, cache_dir=_gtfs_cache_dir(request), transport=None
        )
        key = hashlib.sha256(f"days|{url}".encode()).hexdigest()
        cached = cache.get(key)
        if cached is None:
            with zipfile.ZipFile(RangeFile(url)) as zf:
                cached = {d.isoformat(): n for d, n in service_profile(zf).items()}
            cache.set(key, cached)
        return {date.fromisoformat(d): n for d, n in cached.items()}

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(one, entries))


__all__ = ["project_router", "router"]
