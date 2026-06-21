"""``/api/v1/catalog/*`` — read-only Layer A2 surface.

Per ``docs/architecture/17_API_DESIGN.md``: ETag + ``Cache-Control:
public, max-age=300, must-revalidate``. Catalog values change only on
app release, so a 5-minute client cache is generous and the endpoint is
cheap to serve.

M1 ships ``presets``, ``loaders``, ``enums``. Other catalog endpoints
(``indicators``, ``reports``, ``feature-types``, ``loader-configs``,
``data-sources``) ship as their underlying registries fill in (M5+).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request, Response

from ghsci.api.etag import etagged_json
from ghsci.catalog import (
    DatasetPreset,
    EnumsPayload,
    LoaderEntry,
    enums_payload,
    loader_registry,
    preset_registry,
)

router = APIRouter(prefix="/api/v1/catalog", tags=["catalog"])

_CACHE_CONTROL = "public, max-age=300, must-revalidate"


def _etagged(payload: Any, request: Request) -> Response:
    return etagged_json(payload, request, cache_control=_CACHE_CONTROL)


@router.get("/presets")
def list_presets(
    request: Request,
    loader: str | None = Query(default=None),
) -> Response:
    items: list[DatasetPreset] = preset_registry.list(loader=loader)
    payload = {"items": [p.model_dump(mode="json") for p in items]}
    return _etagged(payload, request)


@router.get("/loaders")
def list_loaders(request: Request) -> Response:
    items: list[LoaderEntry] = loader_registry.list()
    payload = {"items": [entry.model_dump(mode="json") for entry in items]}
    return _etagged(payload, request)


@router.get("/enums")
def get_enums(request: Request) -> Response:
    payload: EnumsPayload = enums_payload()
    return _etagged(payload.model_dump(mode="json"), request)


@router.get("/metrics")
def list_metrics(request: Request) -> Response:
    """Indicator catalog projected as **metric families** — one conceptual
    indicator across its spatial grains (e.g. access to open space at
    sample_point / grid_cell / region), with the preferred display grain. The
    consumption view of the rollup model; backs the results explorer's grain
    selector. Execution still runs per-slug."""
    from ghsci.indicators.metrics import metric_families

    payload = {"items": [f.model_dump(mode="json") for f in metric_families()]}
    return _etagged(payload, request)


@router.get("/gtfs-feeds")
def discover_gtfs_feeds(
    request: Request,
    bbox: str = Query(..., description="AOI as 'west,south,east,north' (EPSG:4326)"),
    provider: str = Query(default="mobilitydatabase"),
) -> Response:
    """GTFS feeds whose coverage intersects the AOI, from an aggregator.

    Read-only discovery for the settings feed selector; the chosen feed is
    downloaded at apply (``GtfsLoader.resolve_runtime_params``). ``mobilitydatabase``
    is keyless; ``transitland`` needs ``DeploymentConfig.gtfs.transitland_api_key``.
    """
    from typing import cast

    from ghsci.api.errors import _problem
    from ghsci.loaders.builtins._gtfs_fetch import (
        GtfsApiKeyMissing,
        GtfsProvider,
        discover_feeds,
    )

    try:
        parts = [float(p) for p in bbox.split(",")]
    except ValueError:
        parts = []
    if len(parts) != 4:
        return _problem(
            request,
            status=400,
            code="invalid_bbox",
            title="Invalid bbox",
            detail="bbox must be 'west,south,east,north' (four EPSG:4326 numbers).",
        )
    if provider not in ("mobilitydatabase", "transitland"):
        return _problem(
            request,
            status=400,
            code="unknown_gtfs_provider",
            title="Unknown provider",
            detail=f"provider must be 'mobilitydatabase' or 'transitland'; got {provider!r}.",
        )

    deployment = getattr(request.app.state, "deployment", None)
    api_key = getattr(getattr(deployment, "gtfs", None), "transitland_api_key", None)
    cache_dir = deployment.cache.dir_for("gtfs") if deployment is not None else None

    try:
        feeds = discover_feeds(
            (parts[0], parts[1], parts[2], parts[3]),
            cast(GtfsProvider, provider),
            api_key=api_key,
            cache_dir=cache_dir,
        )
    except GtfsApiKeyMissing as exc:
        return _problem(
            request,
            status=422,
            code="gtfs_provider_unavailable",
            title="Provider needs a key",
            detail=str(exc),
        )
    except RuntimeError as exc:
        return _problem(
            request,
            status=502,
            code="gtfs_discovery_failed",
            title="Feed discovery failed",
            detail=str(exc),
        )

    payload = {
        "provider": provider,
        "feeds": [f.model_dump(mode="json") for f in feeds],
    }
    return _etagged(payload, request)
