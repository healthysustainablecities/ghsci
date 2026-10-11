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

from typing import Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel

from ghsci.api.etag import etagged_json
from ghsci.api.vocabulary import LocaleDep, localized_countries, localized_metrics
from ghsci.catalog import (
    DatasetPreset,
    LoaderEntry,
    enums_payload,
    loader_registry,
    preset_registry,
)
from ghsci.i18n.languages import Status, offered

# Module level, unlike the registry reads below: the response model is referenced in
# a route decorator, which evaluates at import time. Cheap — ``metrics`` imports the
# registry object, not the builtins that populate it.
from ghsci.indicators.metrics import PublishedMetricsResponse

router = APIRouter(prefix="/api/v1/catalog", tags=["catalog"])

_CACHE_CONTROL = "public, max-age=300, must-revalidate"


def _etagged(payload: Any, request: Request, language: str | None = None) -> Response:
    return etagged_json(
        payload, request, cache_control=_CACHE_CONTROL, language=language
    )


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
def get_enums(request: Request, locale: LocaleDep) -> Response:
    """Country names in the request's language, from CLDR."""
    payload = enums_payload().model_dump(mode="json")
    payload["countries"] = localized_countries(payload["countries"], locale)
    return _etagged(payload, request, locale)


class UiLanguageEntry(BaseModel):
    tag: str
    """BCP 47 (``es``, ``zh-Hant``)."""
    name: str
    """The language in its own words, for the picker: "español"."""
    dir: Literal["ltr", "rtl"]
    status: Status


class UiLanguagesResponse(BaseModel):
    items: list[UiLanguageEntry]


@router.get("/languages", responses={200: {"model": UiLanguagesResponse}})
def list_languages(request: Request) -> Response:
    """The languages a user can choose for the app, base language first: the
    stable and beta ones, plus the preview ones this deployment lists
    (``i18n.preview_languages``). See ``ghsci.i18n.languages``."""
    deployment = getattr(request.app.state, "deployment", None)
    previews = deployment.i18n.preview_languages if deployment is not None else []
    payload = UiLanguagesResponse(
        items=[
            UiLanguageEntry(
                tag=lang.tag, name=lang.name, dir=lang.direction, status=lang.status
            )
            for lang in offered(previews)
        ]
    )
    return _etagged(payload.model_dump(mode="json"), request)


@router.get("/grids")
def list_grids(request: Request) -> Response:
    """The registered canonical lattices (the ``aggregation`` resolution ladder).

    The grid registry is the single source of truth — the UI's resolution
    selector renders from this instead of hardcoding grains. Registry entries
    are append-only and change only on app release, so the catalog cache
    posture applies. Ordered fine→coarse so clients render in array order."""
    from ghsci.loaders.builtins._grid_registry import registered_grids

    items = [
        {"name": name, "cell_size_m": grid.cell_size_m, "crs": grid.crs}
        for name, grid in sorted(
            registered_grids().items(), key=lambda kv: kv[1].cell_size_m
        )
    ]
    return _etagged({"items": items}, request)


@router.get("/metrics", responses={200: {"model": PublishedMetricsResponse}})
def list_metrics(request: Request, locale: LocaleDep) -> Response:
    """The **portal metric catalog** — one entry per conceptual indicator, carrying
    the copy a reader needs (label, one-line summary, unit phrase, topic) and the
    grains it is published at.

    Deliberately narrower than the registry. Each entry is a metric *family* reduced
    to the grains the portal exposes: ``grid_cell`` paints the choropleth,
    ``region`` is the city figure. ``sample_point`` is a compute intermediate and is
    absent, as are the families that exist only at that grain — the distance
    producers. Every indicator still runs; this is what the portal *indexes*, not
    what the pipeline computes.

    Ordered by topic then label, so a client renders in array order and owns no
    ranking table of its own. Copy and order follow the request's language."""
    from ghsci.indicators.metrics import published_metrics

    payload = PublishedMetricsResponse(
        items=localized_metrics(published_metrics(), locale)
    )
    return _etagged(payload.model_dump(mode="json"), request, locale)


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
