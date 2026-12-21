"""``POST /api/v1/projects/{project_id}/address-lookup`` — how far one street address
is from what the city profile counts, read from the published analysis.

The address is geocoded inside the unbuffered study area, matched to the nearest
sample point of the published snapshot (``sample_point.parquet``), and that point's
walking distances are read from the per-point file: the points never touch the
project database. The unbuffered region polygon does, so while a run holds that
database the route answers 409 ``pipeline_running``. The address is never stored, cached, logged or put
in an error; a POST body keeps it out of every URL.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, StringConstraints

from ghsci.api.dependencies import get_control_plane, get_db_gate, get_geocoder
from ghsci.api.errors import GeocoderUnavailableError
from ghsci.api.map_generation import published_snapshot
from ghsci.api.openapi import problem_responses
from ghsci.api.project_db import ensure_project_readable, open_project_backend_or_404
from ghsci.api.routes.access import _per_point_file
from ghsci.geocoding import AddressPoint, GeocodingUnavailable
from ghsci.indicators.access_views import (
    daily_needs_distances,
    horizon_of,
    read_points,
)
from ghsci.indicators.builtins.destinations import distance_slug
from ghsci.launch.run_launcher import resolve_paths
from ghsci.loaders.builtins.region import analysis_region
from ghsci.settings.draft import project_config_from_stored_json
from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["access"])

MAX_SNAP_M = 200.0
"""The furthest a sample point may be from the address and still stand for it."""

Key = Literal[
    "fresh_food_market",
    "convenience",
    "pt_any",
    "pt_gtfs_freq_20",
    "public_open_space_any",
    "large_public_green_space",
]
_KEYS: tuple[Key, ...] = (
    "fresh_food_market",
    "convenience",
    "pt_any",
    "pt_gtfs_freq_20",
    "public_open_space_any",
    "large_public_green_space",
)
_STOPS = tuple(distance_slug(source) for source in ("pt_osm_any", "pt_gtfs_any"))
"""The distance slugs ``pt_any`` is the nearer of, each when the project computed it."""


class AddressLookupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]


class AddressRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: Key
    distance_m: float | None
    """Walking metres to the nearest; ``None``: the search ended without one."""
    horizon_m: float
    """How far the search went, as the access view of ``key`` says it."""


class AddressLookupResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "outside", "no_street_point", "not_found"]
    label: str | None = None
    lon: float | None = None
    lat: float | None = None
    snap_m: float | None = None
    """How far the address is from the sample point whose distances are shown."""
    rows: list[AddressRow] = []
    """Absent for a destination the project did not compute."""
    longest_daily_m: float | None = None
    """The longest of the walks to fresh food, a convenience store and a transport
    stop; ``None`` when any of the three has no result."""


def _slugs(key: Key) -> tuple[str, ...]:
    """The distances ``key`` is the nearest of."""
    return _STOPS if key == "pt_any" else (distance_slug(key),)


def _finite(value: Any) -> float | None:
    number = float(value)
    return number if math.isfinite(number) else None


@router.post(
    "/{project_id}/address-lookup",
    status_code=status.HTTP_200_OK,
    responses=problem_responses(409, 503),
)
async def lookup_address(
    project_id: UUID, body: AddressLookupRequest, request: Request
) -> AddressLookupResponse:
    """The walking distances of the sample point nearest to ``address``.

    - 409 ``precondition_failed`` before an analysis is published.
    - 503 ``geocoder_unavailable`` when the address service is busy or down.
    """
    import shapely

    ensure_project_readable(request, project_id)
    built = published_snapshot(get_control_plane(request), project_id)
    if built is None:
        raise PreconditionFailedError(
            "the project has no published analysis yet",
            context={"project_id": str(project_id)},
        )
    network_mode = project_config_from_stored_json(
        built[1].config_json
    ).street_network.profile
    generation = built[0].output.phase_run_id

    def _read() -> tuple[Any, dict[str, Any]]:
        backend = open_project_backend_or_404(request, project_id)
        rows = backend.feature.list_current_features(feature_type_slug="region")
        region = analysis_region(rows)
        sets = backend.indicator_result.current_succeeded_sets_by_slug(
            network_mode=network_mode
        )
        wanted = {slug for key in _KEYS for slug in _slugs(key)}
        return (
            shapely.from_wkb(region.geometry_wkb_hex) if region else None,
            {slug: sets[slug] for slug in wanted if slug in sets},
        )

    # Only the region and the result-set ids come from the project database; the
    # gate is released before the geocoder and the parquet are touched.
    region, sets = await get_db_gate(request).run(_read, label="address:lookup")
    if region is None or not sets:
        raise PreconditionFailedError(
            "no published distances: run the analysis",
            context={"project_id": str(project_id)},
        )
    per_point = await run_in_threadpool(
        _per_point_file, request, project_id, generation
    )

    try:
        found: AddressPoint | None = await run_in_threadpool(
            get_geocoder(request).locate_address,
            body.address,
            viewbox=tuple(region.bounds),
        )
    except GeocodingUnavailable:
        raise GeocoderUnavailableError(
            "The address lookup is temporarily unavailable."
        ) from None
    if found is None:
        return AddressLookupResponse(status="not_found")
    if not region.covers(shapely.Point(found.lon, found.lat)):
        return AddressLookupResponse(
            status="outside", label=found.label, lon=found.lon, lat=found.lat
        )
    root = resolve_paths(request, ProjectId(project_id)).artifact_root
    return await run_in_threadpool(_figures, found, per_point, sets, root, generation)


def _figures(
    here: AddressPoint,
    per_point: Any,
    sets: dict[str, Any],
    artifact_root: Any,
    generation: str,
) -> AddressLookupResponse:
    import numpy as np
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    import shapely
    from pyproj import Transformer

    from ghsci.analytics.snapshots import open_generation_snapshot

    located = AddressLookupResponse(
        status="no_street_point", label=here.label, lon=here.lon, lat=here.lat
    )
    snapshot = open_generation_snapshot(artifact_root, generation)
    crs = (snapshot.network or {}).get("target_crs")
    points_file = snapshot.directory / "sample_point.parquet"
    if not crs or not points_file.is_file():
        raise PreconditionFailedError(
            "the published snapshot holds no sample points: run the analysis"
        )
    points = pq.read_table(points_file, columns=["id", "geometry"])
    geometry = shapely.from_wkb(points["geometry"].to_pylist())
    to_metric = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    x, y = to_metric.transform(shapely.get_x(geometry), shapely.get_y(geometry))
    ax, ay = to_metric.transform(here.lon, here.lat)
    gaps = np.hypot(np.asarray(x) - ax, np.asarray(y) - ay)
    nearest = int(np.argmin(gaps)) if len(gaps) else -1
    if nearest < 0 or gaps[nearest] > MAX_SNAP_M:
        return located
    point_id = points["id"][nearest].as_py()

    row = pc.index(
        pq.read_table(per_point, columns=["feature_id"])["feature_id"], point_id
    ).as_py()
    if row < 0:
        raise PreconditionFailedError(
            "the published per-point results lack a sample point: run the analysis"
        )
    _, columns = read_points(per_point, sets)
    value = {slug: columns[i][row] for i, slug in enumerate(sets)}

    stops = [value[s] for s in _STOPS if s in value]
    rows = [
        AddressRow(
            key=key,
            distance_m=_finite(np.fmin.reduce([value[slug] for slug in slugs])),
            horizon_m=max(horizon_of(sets[slug]) for slug in slugs),
        )
        for key in _KEYS
        if (slugs := [slug for slug in _slugs(key) if slug in value])
    ]
    daily = None
    if {"fresh_food_market", "convenience", "pt_any"} <= {row.key for row in rows}:
        daily = _finite(
            daily_needs_distances(
                value[distance_slug("fresh_food_market")],
                value[distance_slug("convenience")],
                stops,
            )
        )
    return located.model_copy(
        update={
            "status": "ok",
            "snap_m": float(gaps[nearest]),
            "rows": rows,
            "longest_daily_m": daily,
        }
    )


__all__ = ["router"]
