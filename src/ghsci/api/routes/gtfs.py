"""GTFS helper endpoints.

These endpoints are read-only/project-draft helpers for the settings UI. They do
not persist configuration and do not replace strict apply-time loader validation.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import gettempdir
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from ghsci.api.auth_dependencies import request_owner_id
from ghsci.api.errors import _problem
from ghsci.bundled_data import example_asset_paths, resolve_source_locator
from ghsci.loaders.builtins import _gtfs_fetch
from ghsci.loaders.builtins._gtfs_fetch import (
    GtfsApiKeyMissing,
    GtfsFeedCandidate,
    GtfsFetchSpec,
    GtfsProvider,
)
from ghsci.loaders.builtins._gtfs_preflight import (
    GtfsPreflightRequest,
    GtfsPreflightResult,
    GtfsPreflightSummary,
    preflight_gtfs_feed,
)
from ghsci.loaders.taxonomies.gtfs_vocab import DayOfWeek, RouteType, TimeWindow
from ghsci.uploads import user_uploads_root

router = APIRouter(prefix="/api/v1/gtfs", tags=["gtfs"])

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

    provider: GtfsProvider = "mobilitydatabase"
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
            body.bbox,
            body.provider,
            api_key=_gtfs_api_key(request),
            cache_dir=_gtfs_cache_dir(request),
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
    return getattr(getattr(deployment, "gtfs", None), "transitland_api_key", None)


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
        provider=body.provider,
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


__all__ = ["router"]
