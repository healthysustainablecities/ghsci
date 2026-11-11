"""A project's published results -> its report's ``ReportContext``.

Every value the report prints is ghsci's own, read from the published
generation snapshot (``analytics.snapshots``): the city-level shares, the access
profile, the maps' cells, the study region. The project's settings supply
the names, narrative, photographs, sources and boundary layers; the bundled
25-city reference supplies the comparison values and thresholds (legacy GHSCI's
published constants, S5.4). Legacy's results never enter here.

Nothing here fetches: the maps' imagery comes from ``imagery``, which the report
phase gives (frozen from the deployment's source, ``reports.basemap``).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np
import shapely

from ghsci.analytics.snapshots import GenerationSnapshot
from ghsci.bundled_data import resolve_source_locator
from ghsci.catalog.resolution import resolve_source_selection
from ghsci.indicators.builtins.custom_areas import (
    areas_add_up,
    areas_population,
    areas_shortfall,
)
from ghsci.indicators.builtins.destinations import ROUTED
from ghsci.indicators.builtins.walkability_benchmark import load_25city_reference
from ghsci.indicators.methodology import recorded_methodology, resolve_methodology
from ghsci.loaders.builtins._custom_area_shares import FILE_OVERLAPS_ATTRIBUTE
from ghsci.reports import figures as F
from ghsci.reports.context import (
    AccessBar,
    AccessDestination,
    MapName,
    ReportAreas,
    ReportBasemap,
    ReportCitations,
    ReportContext,
    ReportMap,
    ReportPicture,
    ReportStats,
)
from ghsci.roi._geometry import resolve_metric_crs, validate_where_expression
from ghsci.settings import ProjectConfig
from ghsci.settings.reporting import ReportImage
from ghsci.storage.ids import IndicatorResultSetId

Imagery = Callable[[tuple[float, float, float, float], str, bool], ReportBasemap | None]
"""``(extent, crs, greyscale)`` -> the frozen imagery, or None without it."""

#: The access profile's bars, in legacy's order (``indicators.yml`` :134-170):
#: each destination and the city-level share it draws.
ACCESS: tuple[tuple[AccessDestination, str], ...] = (
    ("food_market", "pop_pct_access_500m_fresh_food_market_score"),
    ("convenience_store", "pop_pct_access_500m_convenience_score"),
    ("any_public_open_space", "pop_pct_access_500m_public_open_space_any_score"),
    ("large_public_open_space", "pop_pct_access_500m_public_open_space_large_score"),
    ("public_transport_stop", "pop_pct_access_500m_pt_any_score"),
    (
        "public_transport_with_regular_service",
        "pop_pct_access_500m_pt_gtfs_freq_20_score",
    ),
)
#: Each map and the grid indicator it shows. Public transport falls back to any
#: stop where the city has no frequent-service share (legacy ``_utils.py``
#: :834-860).
MAPS: dict[MapName, str] = {
    "walkability": "all_cities_walkability",
    "population_density": "local_nh_population_density",
    "intersection_density": "local_nh_intersection_density",
    "public_transport": "pct_access_500m_pt_gtfs_freq_20_score",
    "public_open_space": "pct_access_500m_public_open_space_large_score",
    "green_cover": "grid_green_cover_pct",
    "green_space_access": "pct_access_500m_large_public_green_space_score",
    "land_surface_temperature": "urban_heat_land_surface_temp_c",
    "heat_vulnerability": "urban_heat_guhvi_class",
}
_PT_ANY = "pct_access_500m_pt_any_score"
#: Each map and the custom-area figure it shows when the project reports by
#: areas. Public transport falls back as the grid map does.
AREA_MAPS: dict[MapName, str] = {
    "walkability": "area_pop_all_cities_walkability",
    "population_density": "area_pop_per_sqkm",
    "intersection_density": "area_intersections_per_sqkm",
    "public_transport": "area_pop_pct_access_500m_pt_gtfs_freq_20_score",
    "public_open_space": "area_pop_pct_access_500m_public_open_space_large_score",
    "green_cover": "area_green_cover_pct",
    "green_space_access": "area_pop_pct_access_500m_large_public_green_space_score",
    "land_surface_temperature": "area_pop_urban_heat_land_surface_temp_c",
    "heat_vulnerability": "area_pop_pct_urban_heat_guhvi_class_5_most_vulnerable",
}
_AREA_PT_ANY = "area_pop_pct_access_500m_pt_any_score"
_AREA_POPULATION = "area_population"
_REGION_POPULATION = "region_population"
_GREEN_COVER = "green_cover_pct"
_GREEN_ACCESS = "pop_pct_access_500m_large_public_green_space_score"
_HEAT_MOST_VULNERABLE = "pop_pct_urban_heat_guhvi_class_5_most_vulnerable"
#: Each page family's map, and what it cites: the published method, and the data.
_GREEN_CITATION = (
    "Turner R, Higgs C, Heikinheimo V, et al. Geographical Analysis "
    "2025;57(4):793-808. https://doi.org/10.1111/gean.70023; contains modified "
    "Copernicus Sentinel data, through Earth Search (Element 84)"
)
_HEAT_CITATION = (
    "Turner R, Higgs C, Sun C, et al. Urban Climate 2025;64:102716. "
    "https://doi.org/10.1016/j.uclim.2025.102716; Landsat 8-9 courtesy of the U.S. "
    "Geological Survey, through Microsoft Planetary Computer; contains modified "
    "Copernicus Sentinel data, through Earth Search (Element 84); CHELSA V2.1 (Karger "
    "et al. 2017); global local climate zone map v3 (Demuzere et al. 2022); WorldPop "
    "R2025A age structure; GRDI v1 (CIESIN, Columbia University, "
    "https://doi.org/10.7927/3xxe-ap97), whose SHDI layer derives from Global Data "
    "Lab's SHDI v4.0 (https://globaldatalab.org)"
)
_SHARES = (
    "pop_pct_all_cities_walkability_above_median",
    "pop_pct_nh_population_density_meets_threshold",
    "pop_pct_nh_intersection_density_meets_threshold",
)
#: Every indicator the report draws: its lineage, and its edges in the asset graph.
REPORT_SLUGS: frozenset[str] = frozenset(
    {
        *MAPS.values(),
        _PT_ANY,
        *_SHARES,
        _GREEN_COVER,
        _GREEN_ACCESS,
        _HEAT_MOST_VULNERABLE,
        *(slug for _, slug in ACCESS),
        *AREA_MAPS.values(),
        _AREA_PT_ANY,
        _AREA_POPULATION,
        _REGION_POPULATION,
    }
)
#: What a report by areas reads and a report by grid cells does not.
_AREA_SLUGS = frozenset(
    {*AREA_MAPS.values(), _AREA_PT_ANY, _AREA_POPULATION, _REGION_POPULATION}
)


def build_context(
    snapshot: GenerationSnapshot,
    project: ProjectConfig,
    *,
    imagery: Imagery | None = None,
    local_path: Callable[[str, str], str] | None = None,
    green_spaces: Sequence[Any] = (),
    methodology: str | None = None,
) -> ReportContext:
    """The report context of ``project``'s published ``snapshot``.

    ``local_path(path, field)`` turns a configured file (a photograph, a
    boundary layer; ``field`` names the setting) into one safe to read; the
    report phase stages it through the uploads sandbox. By default only the
    shipped example assets resolve. ``green_spaces`` (WGS 84) are drawn over
    the green space access map: a snapshot holds no open spaces. ``methodology``
    is the one the published results were computed with (``results_methodology``),
    which says whether the city counts its border cells whole; None claims it does
    not, as the area summary does before a run."""
    resolve = local_path or _bundled_only
    region_wgs84, cells_wgs84, results, areas_wgs84 = _read(
        snapshot, project.street_network.profile
    )
    crs = resolve_metric_crs(
        region_wgs84, project.metric_crs.id if project.metric_crs else None
    )
    to_metric = _projector(crs)
    region = to_metric(region_wgs84)
    region_values = {slug: values.get(_REGION_KEY) for slug, values in results.items()}
    reference = load_25city_reference()

    frequent = (
        region_values.get("pop_pct_access_500m_pt_gtfs_freq_20_score") is not None
    )
    by_areas = (
        project.custom_areas is not None
        and project.custom_areas.report_by_areas
        and any(
            area in results.get(slug, {})
            for slug in AREA_MAPS.values()
            for area in areas_wgs84
        )
    )
    maps: dict[MapName, ReportMap] = {}
    # every polygon in one PROJ call, not one call per polygon
    drawn_wgs84 = (
        {i: geometry for i, (geometry, _) in areas_wgs84.items()}
        if by_areas
        else cells_wgs84
    )
    shapes = dict(
        zip(
            drawn_wgs84,
            to_metric(np.array(list(drawn_wgs84.values()), dtype=object)),
            strict=True,
        )
    )
    overlapping = by_areas and any(o for _, o in areas_wgs84.values())
    for name, slug in MAPS.items():
        if name == "public_transport" and not frequent:
            slug = _PT_ANY
        if by_areas:
            shown = _AREA_PT_ANY if slug == _PT_ANY else AREA_MAPS[name]
        else:
            shown = slug
        values = results.get(shown, {})
        valued = [
            (shapes[i], float(v)) for i, v in sorted(values.items()) if i in shapes
        ]
        if not valued:
            continue
        # the target is a neighbourhood's: an area's gross density has none
        threshold = None if by_areas else reference.thresholds.get(slug)
        drawn = F.report_map(
            name,
            valued,
            region,
            threshold.criteria if threshold else None,
            on_top=(
                list(to_metric(np.array(list(green_spaces), dtype=object)))
                if name == "green_space_access" and len(green_spaces)
                else ()
            ),
            by_areas=by_areas,
            overlapping=overlapping,
        )
        if imagery is not None:
            drawn = drawn.model_copy(
                update={"basemap": imagery(drawn.extent, crs, True)}
            )
        maps[name] = drawn

    reporting = project.reporting
    layers = {
        kind: to_metric_layer(
            resolve(layer.path, f"reporting.boundary_layers.{kind}.path"),
            layer.where,
            crs,
        )
        for kind, layer in reporting.boundary_layers.items()
    }
    study_region = F.study_region_map(
        region, layers.get("urban"), layers.get("administrative")
    )
    if imagery is not None:
        frozen = imagery(study_region.extent, crs, False)
        study_region = study_region.model_copy(update={"basemap": frozen})

    population = resolve_source_selection(project.sources.population).metadata
    osm = resolve_source_selection(project.sources.osm).metadata
    boundary_citations = [reporting.boundary_citation] + [
        layer.citation for layer in reporting.boundary_layers.values()
    ]
    thresholds = reference.thresholds
    season = _hot_season(snapshot) if "land_surface_temperature" in maps else ("", "")
    imagery_citations = [
        citation
        for present, citation in (
            ("green_cover" in maps or "green_space_access" in maps, _GREEN_CITATION),
            ("land_surface_temperature" in maps, _HEAT_CITATION),
        )
        if present
    ]
    areas = None
    if by_areas:
        people = [results.get(_AREA_POPULATION, {}).get(i) for i in areas_wgs84]
        region_population = region_values.get(_REGION_POPULATION)
        border_cells_whole = (
            methodology is not None
            and resolve_methodology(methodology).population_border_cells == "whole"
        )
        areas = ReportAreas(
            count=len(areas_wgs84),
            adds_up=areas_add_up(people, region_population),
            shortfall=areas_shortfall(
                area_people=people,
                region_population=region_population,
                border_cells_whole=border_cells_whole,
            ),
            areas_population=areas_population(people),
            region_population=region_population,
        )
    return ReportContext(
        created_at=datetime.fromisoformat(
            str(snapshot.manifest["created_at"]).replace("Z", "+00:00")
        ),
        city_name=project.name,
        country_code=project.country.code if project.country else None,
        year=project.target_year,
        reporting=reporting,
        authors=list(project.documentation.authors),
        cover_image=_picture(
            reporting.cover_image, resolve, "reporting.cover_image.path"
        ),
        introduction_image=_picture(
            reporting.introduction_image, resolve, "reporting.introduction_image.path"
        ),
        population_name=population.title or "",
        citations=ReportCitations(
            population="; ".join(population.citations),
            # the boundary's citation and the boundary layers', each once, as
            # legacy joins them (ghsci.py :3083-3099)
            boundaries="; ".join(dict.fromkeys(c for c in boundary_citations if c)),
            osm="; ".join(osm.citations),
            imagery="; ".join(imagery_citations),
        ),
        boundary_sources=[
            reporting.boundary_layers[kind].source
            for kind in ("administrative", "urban")
            if kind in reporting.boundary_layers
        ],
        stats=ReportStats(
            walkability_above_median=region_values.get(_SHARES[0]),
            population_density_meets=region_values.get(_SHARES[1]),
            intersection_density_meets=region_values.get(_SHARES[2]),
            public_transport=region_values.get(
                "pop_pct_access_500m_pt_gtfs_freq_20_score"
                if frequent
                else "pop_pct_access_500m_pt_any_score"
            ),
            public_transport_frequent=frequent,
            large_open_space=region_values.get(
                "pop_pct_access_500m_public_open_space_large_score"
            ),
            population_density_threshold=thresholds[
                "local_nh_population_density"
            ].criteria,
            intersection_density_threshold=thresholds[
                "local_nh_intersection_density"
            ].criteria,
            green_cover=region_values.get(_GREEN_COVER),
            green_space_access=region_values.get(_GREEN_ACCESS),
            heat_most_vulnerable=region_values.get(_HEAT_MOST_VULNERABLE),
            hot_season_start=season[0],
            hot_season_end=season[1],
        ),
        maps=maps,
        study_region=study_region,
        access_profile=[
            AccessBar(
                destination=destination,
                value=region_values.get(slug),
                p25=reference.access[slug].p25,
                p50=reference.access[slug].p50,
                p75=reference.access[slug].p75,
            )
            for destination, slug in ACCESS
        ],
        areas=areas,
    )


_REGION_KEY = "region"


def _read(
    snapshot: GenerationSnapshot, mode: str
) -> tuple[
    Any,
    dict[str, Any],
    dict[str, dict[str, float]],
    dict[str, tuple[Any, bool]],
]:
    """The analysis region (WGS 84), the grid cells it covers by id (WGS 84),
    the results the report needs by slug, computed on the ``mode`` network
    (a snapshot carries every mode the project computed): grid and area values
    by feature id, and the region's under ``_REGION_KEY``; and the custom areas
    by id (WGS 84) with whether their file's areas overlap, none when the
    snapshot has no areas. Cells and the region are the snapshot's reporting
    scope when it has one."""
    slugs = sorted(REPORT_SLUGS)
    with snapshot.session() as con:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        scoped = "scope" in tables

        def ids(grain: str) -> str:
            return (
                f"id IN (SELECT feature_id FROM scope WHERE type_slug = '{grain}')"  # noqa: S608 - grain is 'region' or 'grid_cell'
                if scoped
                else "TRUE"
            )

        rows = con.execute(
            f"SELECT id, ST_AsWKB(geometry) FROM region WHERE {ids('region')} ORDER BY id"  # noqa: S608
        ).fetchall()
        if not rows:
            raise ValueError(
                f"snapshot {snapshot.data_generation} has no analysis region"
            )
        region_id = str(rows[0][0])
        region = shapely.from_wkb(bytes(rows[0][1]))
        grid = con.execute(
            f"SELECT id, ST_AsWKB(geometry) FROM grid_cell WHERE {ids('grid_cell')}"  # noqa: S608
        ).fetchall()
        cells = dict(
            zip(
                (str(i) for i, _ in grid),
                shapely.from_wkb([bytes(g) for _, g in grid]),
                strict=True,
            )
        )
        areas: dict[str, tuple[Any, bool]] = {}
        if "custom_area" in tables:
            rows = con.execute(
                f"SELECT id, ST_AsWKB(geometry), {FILE_OVERLAPS_ATTRIBUTE} "  # noqa: S608 - a constant
                "FROM custom_area"
            ).fetchall()
            areas = {
                str(i): (
                    shapely.from_wkb(bytes(g)),
                    o is not None and json.loads(o) is True,
                )
                for i, g, o in rows
            }
        found = con.execute(
            "SELECT feature_id, indicator_slug, value_numeric FROM indicator_results "  # noqa: S608
            f"WHERE indicator_slug IN ({', '.join('?' for _ in slugs)}) "
            "AND value_numeric IS NOT NULL AND network_mode = ?",
            [*slugs, mode],
        ).fetchall()
    results: dict[str, dict[str, float]] = {}
    for feature_id, slug, value in found:
        if isinstance(value, float) and math.isnan(value):
            continue
        key = _REGION_KEY if str(feature_id) == region_id else str(feature_id)
        results.setdefault(slug, {})[key] = float(value)
    return region, cells, results, areas


def _hot_season(snapshot: GenerationSnapshot) -> tuple[str, str]:
    """The season's first and last day, ISO. The loader's end is the day after."""
    with snapshot.session() as con:
        days = dict(
            con.execute(
                "SELECT attribute_key, value_text FROM observations "
                "WHERE attribute_key IN ('hot_season_start', 'hot_season_end')"
            ).fetchall()
        )
    if len(days) < 2:
        return "", ""
    last = date.fromisoformat(days["hot_season_end"]) - timedelta(days=1)
    return str(days["hot_season_start"]), last.isoformat()


def large_green_spaces(project_backend: Any) -> list[Any]:
    """The large public green spaces (WGS 84) the access map draws: the open spaces
    the destination registry routes to."""
    green = next(d for d in ROUTED if d.key == "large_public_green_space")
    flagged = {
        row.feature_id
        for row in project_backend.observation.list_current_observations(
            feature_type_slug=green.type_slug
        )
        if row.attribute_key == green.required_observation and row.value_numeric == 1
    }
    return [
        shapely.from_wkb(feature.geometry_wkb_hex)
        for feature in project_backend.feature.list_current_features(
            feature_type_slug=green.type_slug
        )
        if feature.id in flagged
        and float((feature.attributes_json or {}).get("area_ha", 0))
        >= float(green.criterion)
    ]


def _projector(crs: str) -> Callable[[Any], Any]:
    from pyproj import Transformer

    transformer = Transformer.from_crs("EPSG:4326", crs, always_xy=True)

    def project(geometry: Any) -> Any:
        return shapely.transform(
            geometry,
            lambda xy: np.column_stack(transformer.transform(xy[:, 0], xy[:, 1])),
        )

    return project


def report_settings_identity(project: ProjectConfig) -> dict[str, Any]:
    """What the report reads of the settings itself (here and in ``about.py``):
    its own text, the name and authors, the datasets it cites, and how the
    analysis it describes was set up. The results arrive as the indicator
    phase's output. ``version`` re-renders every project's report when the report
    itself changes. The report phase's fingerprint, and the impact preview's
    report node, are over this."""

    def dump(value: Any) -> Any:
        return None if value is None else value.model_dump(mode="json", by_alias=True)

    return {
        "reporting": dump(project.reporting),
        "name": project.name,
        "authors": list(project.documentation.authors),
        "sources": dump(project.sources),
        "country": dump(project.country),
        "target_year": project.target_year,
        "metric_crs": dump(project.metric_crs),
        "methodology": project.methodology,
        "travel_mode": project.street_network.profile,
        "aggregation": dump(project.aggregation),
        "version": 1,
        # only when on: every other project's report stays as it is
        **({"urban_heat": True} if project.urban_heat.enabled else {}),
        **(
            {"custom_areas_report": True}
            if project.custom_areas is not None
            and project.custom_areas.report_by_areas
            and project.custom_areas.path
            else {}
        ),
    }


def report_slugs(*, by_areas: bool) -> frozenset[str]:
    """The indicators the report reads: the areas' only for a report drawn by areas."""
    return REPORT_SLUGS if by_areas else REPORT_SLUGS - _AREA_SLUGS


def result_set_ids(
    snapshot: GenerationSnapshot, mode: str, *, by_areas: bool = False
) -> list[str]:
    """The indicator result sets the report's values come from (lineage): the
    areas' only for a report drawn by areas, so a report by grid cells keeps its
    lineage and its date."""
    return _set_ids(snapshot, report_slugs(by_areas=by_areas), mode)


def results_methodology(
    snapshot: GenerationSnapshot,
    mode: str,
    result_set: Callable[[IndicatorResultSetId], Any],
) -> str | None:
    """The methodology the city's population in ``snapshot`` was computed with, as
    its result set (``result_set(id)``) records it: ``recorded_methodology``, which
    "About these figures" reads too. None when the snapshot has no city population."""
    found = _set_ids(snapshot, {_REGION_POPULATION}, mode)
    if not found:
        return None
    published = result_set(IndicatorResultSetId(UUID(found[0])))
    recorded = recorded_methodology(published.lineage_json, published.parameters_json)
    return str(recorded["version"])


def _set_ids(
    snapshot: GenerationSnapshot, slugs: Iterable[str], mode: str
) -> list[str]:
    """The result sets of ``slugs`` on the ``mode`` network in ``snapshot``."""
    slugs = sorted(slugs)
    with snapshot.session() as con:
        rows = con.execute(
            "SELECT DISTINCT result_set_id FROM indicator_results "  # noqa: S608
            f"WHERE indicator_slug IN ({', '.join('?' for _ in slugs)}) "
            "AND network_mode = ? ORDER BY 1",
            [*slugs, mode],
        ).fetchall()
    return [str(row[0]) for row in rows if row[0] is not None]


def _bundled_only(path: str, field: str) -> str:
    """The shipped example assets (``package://`` locators); nothing else."""
    from ghsci.bundled_data import is_package_locator

    if not is_package_locator(path):
        raise ValueError(f"{field}: {path!r} is not a shipped example asset")
    return str(resolve_source_locator(path))


#: GDAL's comparison words, as the region grammar spells them.
_SQL_WORDS = {"AND": "and", "OR": "or", "NOT": "not", "IN": "in"}


def _from_gdal_comparisons(where: str) -> str | None:
    """``where`` in GDAL's comparison subset (``=``, ``<>``, ``AND``, ``OR``,
    ``NOT``, ``IN``, ``'…'`` strings with ``''`` for a quote) rewritten in the
    region grammar, or None when it is not that. It only respells: the result
    is validated like any other filter, so nothing more is allowed."""
    import io
    import tokenize

    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(where.strip()).readline))
    except (tokenize.TokenError, SyntaxError):
        return None
    pieces: list[str] = []
    literal: str | None = None  # the string just written, which '' continues
    end = (0, 0)
    for token in tokens:
        kind, text = token.type, token.string
        if kind == tokenize.STRING:
            if len(text) < 2 or text[0] != "'" or text[-1] != "'":
                return None  # "…" is an identifier in SQL; prefixes are Python's
            value = text[1:-1]  # SQL has no backslash escapes
            if literal is not None and token.start == end:
                literal += "'" + value
                pieces[-1] = repr(literal)
            else:
                literal = value
                pieces.append(repr(value))
        else:
            literal = None
            if kind == tokenize.OP and text == "=":
                text = "=="
            elif kind == tokenize.OP and text == "<>":  # one token before 3.13
                text = "!="
            elif (
                kind == tokenize.OP
                and text == ">"
                and pieces[-1:] == ["<"]
                and token.start == end
            ):
                pieces[-1], text = "!=", ""
            elif kind == tokenize.NAME and text.upper() in _SQL_WORDS:
                text = _SQL_WORDS[text.upper()]
            pieces.append(text)
        end = token.end
    return " ".join(piece for piece in pieces if piece.strip())


def _region_filter(where: str) -> str:
    """``where`` in the region grammar: as written when it is (the documented
    form), else respelled from GDAL's comparisons, which legacy's boundary
    filters were written in (``ogr2ogr -where``) and this setting took until
    SEC-3b. ``ValueError`` for anything else."""
    context = "report boundary layer"
    try:
        validate_where_expression(where, context=context)
    except ValueError as refused:
        respelled = _from_gdal_comparisons(where)
        if respelled is None:
            raise
        try:
            validate_where_expression(respelled, context=context)
        except ValueError:
            raise refused from None
        return respelled
    return where


def to_metric_layer(path: str, where: str | None, crs: str) -> Any:
    """A boundary layer's features (``where`` filters them, as for a region
    file), dissolved, in ``crs``.

    The filter is applied here, never handed to GDAL: pyogrio's ``where`` is
    pasted into the driver's own SQL (SQLite, for a GeoPackage), and this is
    project config that anyone who can edit the project writes."""
    import pyogrio

    query = None if where is None else _region_filter(where)
    frame = pyogrio.read_dataframe(path)
    if query is not None:
        frame = frame.query(query)
    return shapely.union_all(frame.to_crs(crs).geometry.to_numpy())


def _picture(
    image: ReportImage | None, resolve: Callable[[str, str], str], field: str
) -> ReportPicture | None:
    if image is None:
        return None
    data = Path(resolve(image.path, field)).read_bytes()
    return ReportPicture(image=data, credit=image.credit, description=image.description)


__all__ = [
    "ACCESS",
    "AREA_MAPS",
    "MAPS",
    "Imagery",
    "build_context",
    "large_green_spaces",
    "result_set_ids",
    "to_metric_layer",
]
