"""What the report's "About these figures" page states (``ReportAbout``).

Read by the report phase from what the figures already record about themselves,
nothing computed again: the methodology and the software each result set was
stamped with (``IndicatorWorker.run_indicator``), the OpenStreetMap replication
time the OSM run's prepared extract keeps, the hours and days the GTFS run
measured, the population dataset that run was certified as, the project's grid
and its methodology's transit coverage gate, the days the data was retrieved
(``catalog.vintages``), and the data credits
(``catalog.attribution``, the registry the downloads and the map read too).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ghsci.catalog.attribution import osm_replication_timestamp, read_credits, run_of
from ghsci.catalog.resolution import (
    resolve_project_sources_json,
    resolve_source_selection,
)
from ghsci.catalog.vintages import SHAPE_ROLES, input_vintages
from ghsci.imagery import lcz
from ghsci.indicators.methodology import recorded_methodology
from ghsci.loaders.builtins._layer_roles import LANDSAT_HOT_SEASON, S2_HOT_SEASON
from ghsci.reports.context import (
    ReportAbout,
    ReportImagery,
    ReportMethod,
    ReportTimetables,
)
from ghsci.settings import ProjectConfig

#: Where ``legacy_ee`` reads the zones, the ages and GRDI.
_EARTH_ENGINE = "Earth Engine"


def about_figures(
    project_backend: Any,
    project: ProjectConfig,
    *,
    data_generation: str,
    result_sets: Iterable[Any],
    inputs: dict[str, Any] | None = None,
) -> ReportAbout:
    """The page for the results in ``result_sets``, computed on the data the
    data-preparation phase ``data_generation`` prepared (each source's run is
    ``run_of`` it). ``inputs`` is that phase's record (``workflow.provenance``)."""
    sets = list(result_sets)
    sources: dict[str, Any] = {}
    for row in project_backend.source_catalog.list():
        sources.setdefault(row.integration_role, row)

    def run(role: str) -> Any:
        source = sources.get(role)
        return run_of(project_backend, source, data_generation) if source else None

    methods = (recorded_methodology(rs.lineage_json, rs.parameters_json) for rs in sets)
    return ReportAbout(
        methods=list(
            dict.fromkeys(
                ReportMethod(
                    label=str(m.get("label") or m.get("version")),
                    policy_sha256=m.get("policy_sha256"),
                )
                for m in methods
            )
        ),
        software=sorted({str(rs.code_version) for rs in sets if rs.code_version}),
        osm_replication=_replication(project_backend, run("osm")),
        timetables=_timetables(run("gtfs")) if project.sources.gtfs else None,
        population=_population(run("population"), project),
        retrieved=retrieval_days(
            inputs, json.loads(resolve_project_sources_json(project))
        )
        if inputs
        else {},
        grain_m=_grain_m(project),
        imagery=_imagery(project_backend, data_generation),
        credits=read_credits(
            project_backend, data_generation=data_generation, project=project
        ),
    )


def retrieval_days(
    inputs: dict[str, Any], settings: dict[str, Any]
) -> dict[date, list[str]]:
    """The data in the record ``inputs`` by the day it was fetched, earliest first."""
    days: dict[date, list[str]] = {}
    for vintage in input_vintages(inputs, settings):
        if vintage.retrieved_at and vintage.role not in SHAPE_ROLES:
            named = days.setdefault(vintage.retrieved_at.astimezone(UTC).date(), [])
            if vintage.title not in named:
                named.append(vintage.title)
    return dict(sorted(days.items()))


def _run_details(project_backend: Any, data_generation: str) -> dict[str, Any]:
    """The green space and urban heat runs' details, by slot, as they recorded them."""
    return {
        row.slot_name: run.details_json
        for row in project_backend.source_catalog.list()
        if row.slot_name in ("greenness", "urban_heat")
        and (run := run_of(project_backend, row, data_generation)) is not None
    }


def heat_run_method(project_backend: Any, data_generation: str) -> str | None:
    """The method of the urban heat run behind ``data_generation``; None without
    one."""
    method = (
        _run_details(project_backend, data_generation).get("urban_heat") or {}
    ).get("method")
    return str(method) if method is not None else None


def _imagery(project_backend: Any, data_generation: str) -> ReportImagery | None:
    """What the green space and urban heat runs read, as they recorded it."""
    details = _run_details(project_backend, data_generation)
    if not details:
        return None
    green, heat = details.get("greenness") or {}, details.get("urban_heat") or {}
    season = heat.get("hot_season")
    worldpop = heat.get("worldpop") or {}
    grdi = heat.get("grdi") or {}
    scenes = heat.get("scene_ids") or {}
    # ``legacy_ee`` reads the zones, the ages and GRDI on Earth Engine
    on_ee = heat.get("method") == "legacy_ee"
    return ReportImagery(
        green_year=green.get("year"),
        green_scenes=green.get("scenes_found"),
        hot_season=(
            (
                season[0],
                (date.fromisoformat(season[1]) - timedelta(days=1)).isoformat(),
            )
            if season
            else None
        ),
        landsat_scenes=_count(scenes.get(LANDSAT_HOT_SEASON)),
        sentinel2_scenes=_count(scenes.get(S2_HOT_SEASON)),
        climate_zones=(
            _EARTH_ENGINE
            if on_ee
            else lcz.VERSION
            if (heat.get("inputs") or {}).get("lcz")
            else None
        ),
        age_structure=(
            _EARTH_ENGINE
            if on_ee
            else f"{worldpop['release']}, {worldpop['year']}"
            if worldpop
            else None
        ),
        # SHDI and IMR: legacy's GUHVI assets under ``legacy_ee``, else GRDI
        deprivation=(
            f"GUHVI assets, {_EARTH_ENGINE}"
            if on_ee
            else f"GRDI {grdi['version']}"
            if grdi and not grdi.get("missing_files")
            else None
        ),
    )


def _count(by_collection: dict[str, list[str]] | None) -> int:
    """Scenes across a layer's collections, each once: ``legacy_ee`` reads a Landsat
    scene from two collections under one id."""
    return len({i for ids in (by_collection or {}).values() for i in ids})


def _replication(project_backend: Any, run: Any) -> datetime | None:
    manifests = getattr(project_backend, "loader_manifest", None)
    if run is None or manifests is None:
        return None
    stamp = osm_replication_timestamp(manifests.get_manifest(str(run.id)))
    try:
        moment = datetime.fromisoformat(stamp) if stamp else None
    except ValueError:
        return None
    if moment is not None and moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment


def _timetables(run: Any) -> ReportTimetables | None:
    """The GTFS run's window and days, as its loader read them (the two
    parameters only: the rest of a stored run's need not validate today)."""
    from pydantic import TypeAdapter, ValidationError

    from ghsci.loaders.builtins.gtfs import GtfsLoaderParams
    from ghsci.loaders.taxonomies.gtfs_vocab import (
        DAYS_OF_WEEK,
        DayOfWeek,
        TimeWindow,
        resolve_service_days,
        time_window_to_hhmm,
    )

    if run is None:
        return None
    params = run.parameters_json or {}
    default = GtfsLoaderParams.model_fields["time_window"].default
    try:
        window: TimeWindow = TypeAdapter(TimeWindow).validate_python(
            params.get("time_window", default)
        )
        chosen: tuple[DayOfWeek, ...] | None = TypeAdapter(
            tuple[DayOfWeek, ...] | None
        ).validate_python(params.get("service_days"))
    except ValidationError:
        return None
    start, end = time_window_to_hhmm(window)
    days = resolve_service_days(window, chosen)
    return ReportTimetables(
        start=start[:5],
        end=end[:5],
        days=sorted(DAYS_OF_WEEK.index(day) for day in days),
    )


def _population(run: Any, project: ProjectConfig) -> str | None:
    """The product the grid was built from, as its run was certified, with the
    year of the epoch a fetch read; a custom raster as the settings name it;
    None for a raster proven to be no product."""
    from ghsci.loaders.builtins._population_dataset_registry import (
        population_certification,
    )

    details = run.details_json if run is not None else {}
    certified = population_certification(details)
    if certified and certified.get("certification_kind") != "operator_declared":
        fetch = (details.get("population_source") or {}).get("fetch") or {}
        year = fetch.get("year")
        title = str(certified.get("title"))
        return f"{title}, {year}" if isinstance(year, int) else title
    if project.sources.population.preset is None:
        return resolve_source_selection(project.sources.population).metadata.title
    return None


def _grain_m(project: ProjectConfig) -> float | None:
    from ghsci.loaders.builtins._grid_registry import get_grid

    aggregation = project.aggregation
    if aggregation.method == "legacy_grid":
        return aggregation.cell_size_m
    if aggregation.method == "metric_regular":
        return aggregation.grid_size_m
    if aggregation.method == "canonical":
        return get_grid(aggregation.active_grid_name).cell_size_m
    return aggregation.resample_m


__all__ = ["about_figures", "retrieval_days"]
