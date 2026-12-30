"""Tier 2 — the report's context from a published snapshot: every value the
project's own, read from a small snapshot written here (parquet + manifest, as
``spatial.snapshots`` writes them), in Las Palmas so the example project's CRS
and boundary layers apply."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import shapely

from ghsci.analytics.snapshots import open_generation_snapshot
from ghsci.indicators.methodology import methodology_identity, resolve_methodology
from ghsci.reports import figures as F
from ghsci.reports.build import (
    AREA_MAPS,
    GRID_LAYER_MAPS,
    MAPS,
    build_context,
    large_green_spaces,
    report_settings_identity,
    result_set_ids,
    results_methodology,
    to_metric_layer,
)
from ghsci.reports.context import ReportBasemap
from ghsci.roi._where import WhereError
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.examples import las_palmas_template
from ghsci.settings.project_config import MetricCRS
from ghsci.storage.duckdb.geoparquet import write_geoparquet
from ghsci.storage.duckdb.spatial_session import spatial_session

pytestmark = pytest.mark.unit

GENERATION = "01a1254c-0000-7000-8000-000000000000"
MODE = "ghsci_pedestrian"
REGION_ID = "region-1"
RESULT_SET = "0192f0a0-0000-7000-8000-00000000000a"
# a 4 x 4 block of ~100 m cells in central Las Palmas (WGS 84)
WEST, SOUTH, STEP = -15.4300, 28.1000, 0.001


def _cells() -> dict[str, shapely.Polygon]:
    return {
        f"cell-{i}-{j}": shapely.box(
            WEST + i * STEP,
            SOUTH + j * STEP,
            WEST + (i + 1) * STEP,
            SOUTH + (j + 1) * STEP,
        )
        for i in range(4)
        for j in range(4)
    }


REGION_VALUES = {
    "pop_pct_access_500m_fresh_food_market_score": 60.0,
    "pop_pct_access_500m_convenience_score": 70.0,
    "pop_pct_access_500m_public_open_space_any_score": 80.0,
    "pop_pct_access_500m_public_open_space_large_score": 50.0,
    "pop_pct_access_500m_pt_any_score": 90.0,
    "pop_pct_access_500m_pt_gtfs_freq_20_score": 85.0,
    "pop_pct_all_cities_walkability_above_median": 97.5,
    "pop_pct_nh_population_density_meets_threshold": 94.25,
    "pop_pct_nh_intersection_density_meets_threshold": 99.5,
}
GRID_SLUGS = (
    "all_cities_walkability",
    "local_nh_population_density",
    "local_nh_intersection_density",
    "pct_access_500m_pt_gtfs_freq_20_score",
    "pct_access_500m_pt_any_score",
    "pct_access_500m_public_open_space_large_score",
)


def _write_observations(
    con: Any,
    directory: Path,
    rows: Sequence[tuple[str, str, float | None, str | None]] = (),
) -> None:
    """The snapshot's observations: ``(feature, key, number, text)`` rows."""
    con.execute(
        "CREATE OR REPLACE TEMP TABLE obs (feature_id VARCHAR, "
        "attribute_key VARCHAR, value_numeric DOUBLE, value_text VARCHAR)"
    )
    if rows:
        con.executemany("INSERT INTO obs VALUES (?, ?, ?, ?)", rows)
    con.execute(f"COPY obs TO '{directory / 'observations.parquet'}' (FORMAT PARQUET)")


SEASON = [
    (REGION_ID, "hot_season_start", None, "2025-07-01"),
    (REGION_ID, "hot_season_end", None, "2025-11-01"),
]


def write_snapshot(root: Path, region_values: dict[str, float]) -> Path:
    """A generation snapshot under ``root`` (the project's artifact root):
    the region, 16 cells of which the scope keeps 15, and the results."""
    directory = root / "snapshots" / GENERATION
    directory.mkdir(parents=True)
    cells = _cells()
    region = shapely.box(WEST - 0.0005, SOUTH - 0.0005, WEST + 0.0045, SOUTH + 0.0045)
    scoped = sorted(cells)[:-1]  # one cell lies in the buffer, outside the scope
    results = [(REGION_ID, slug, value) for slug, value in region_values.items()]
    for n, cell in enumerate(sorted(cells)):
        for k, slug in enumerate(GRID_SLUGS):
            results.append((cell, slug, float(n * 10 + k)))
    results.append(
        (sorted(cells)[0], "all_cities_walkability", float("nan"))
    )  # duplicate NaN, dropped
    files = {}
    with spatial_session() as con:
        # The layers go through the snapshot's own writer, so the report reads
        # what a published snapshot holds: Hilbert order, the native type.
        for name, rows in (
            ("region", [(REGION_ID, region.wkt)]),
            ("grid_cell", [(i, g.wkt) for i, g in sorted(cells.items())]),
        ):
            values = ", ".join(f"('{i}', ST_GeomFromText('{w}'))" for i, w in rows)
            write_geoparquet(
                con,
                select_sql="SELECT col0 AS id, NULL::VARCHAR AS name, "  # noqa: S608
                f"col1 AS geometry FROM (VALUES {values})",
                output_path=directory / f"{name}.parquet",
            )
            files[f"{name}.parquet"] = {}
        values = ", ".join(
            f"('{f}', '{s}', '{MODE}', {v if v == v else 'NULL'}::DOUBLE)"
            for f, s, v in results
        )
        con.execute(
            "COPY (SELECT col0 AS feature_id, col1 AS indicator_slug, col2 AS network_mode, "  # noqa: S608
            f"'{RESULT_SET}' AS result_set_id, col3 AS value_numeric FROM (VALUES {values})) "
            f"TO '{directory / 'indicator_results.parquet'}' (FORMAT PARQUET)"
        )
        scope = ", ".join(
            [f"('{REGION_ID}', 'region')"] + [f"('{c}', 'grid_cell')" for c in scoped]
        )
        con.execute(
            "COPY (SELECT col0 AS feature_id, col1 AS type_slug "  # noqa: S608
            f"FROM (VALUES {scope})) TO '{directory / 'scope.parquet'}' (FORMAT PARQUET)"
        )
        _write_observations(con, directory)
    files |= {
        "indicator_results.parquet": {},
        "scope.parquet": {},
        "observations.parquet": {},
    }
    (directory / "manifest.json").write_text(
        json.dumps(
            {
                "snapshot_schema_version": 2,
                "data_generation": GENERATION,
                "created_at": "2026-10-10T10:12:26Z",
                "files": files,
            }
        )
    )
    return root


def test_every_value_is_the_projects_own(tmp_path: Path) -> None:
    snapshot = open_generation_snapshot(write_snapshot(tmp_path, REGION_VALUES))
    context = build_context(snapshot, las_palmas_template())
    s = context.stats
    assert (
        s.walkability_above_median,
        s.population_density_meets,
        s.intersection_density_meets,
    ) == (97.5, 94.25, 99.5)
    assert (s.public_transport, s.public_transport_frequent, s.large_open_space) == (
        85.0,
        True,
        50.0,
    )
    # the 25-city thresholds, from the bundled reference (R-09)
    assert (s.population_density_threshold, s.intersection_density_threshold) == (
        5700.0,
        100.0,
    )
    assert [b.value for b in context.access_profile] == [
        60.0,
        70.0,
        80.0,
        50.0,
        90.0,
        85.0,
    ]
    assert context.access_profile[0].p50 == 35.18  # reference, not the project's
    assert context.created_at.isoformat() == "2026-10-10T10:12:26+00:00"
    project = las_palmas_template()
    assert (context.city_name, context.year) == (project.name, project.target_year)
    assert context.boundary_sources == [
        project.reporting.boundary_layers["administrative"].source,
        project.reporting.boundary_layers["urban"].source,
    ]


def test_distances_and_thresholds_are_those_of_the_results(tmp_path: Path) -> None:
    walk = SimpleNamespace(parameters_json={"threshold_m": 800})
    context = build_context(
        open_generation_snapshot(write_snapshot(tmp_path, REGION_VALUES)),
        las_palmas_template(),
        result_sets={  # type: ignore[arg-type]
            "pop_pct_access_500m_pt_gtfs_freq_20_score": walk,
            "pct_access_500m_pt_gtfs_freq_20_score": walk,
            "local_nh_population_density_meets_threshold": SimpleNamespace(
                parameters_json={"threshold": 4000}
            ),
        },
    )
    s = context.stats
    assert (s.public_transport_distances_m, s.large_open_space_distances_m) == (
        [800],
        [500],
    )
    assert [b.distances_m for b in context.access_profile] == [[500]] * 5 + [[800]]
    assert (
        s.population_density_threshold,
        s.population_density_threshold_published,
        s.intersection_density_threshold_published,
    ) == (4000.0, False, True)
    assert context.maps["population_density"].criteria == 4000.0


def test_maps_show_the_scoped_cells_with_values(tmp_path: Path) -> None:
    context = build_context(
        open_generation_snapshot(write_snapshot(tmp_path, REGION_VALUES)),
        las_palmas_template(),
    )
    assert set(context.maps) == {
        "walkability",
        "population_density",
        "intersection_density",
        "public_transport",
        "public_open_space",
    }
    density = context.maps["population_density"]
    # 15 scoped cells (the 16th is in the buffer): values 1, 11, ..., 141
    assert (density.data_min, density.data_max, density.criteria) == (
        1.0,
        141.0,
        5700.0,
    )
    assert context.maps["walkability"].criteria is None
    # the extent is the scoped cells' bounds, in the project's metric CRS (EPSG:5635)
    xmin, ymin, xmax, ymax = density.extent
    assert 1_800_000 < xmin < xmax < 1_830_000 and 970_000 < ymin < ymax < 1_000_000
    assert context.study_region is not None and context.study_region.width_m > 400
    # no green or heat results: no imagery to cite
    assert context.citations.imagery == ""
    assert context.stats.hot_season_start == ""


def test_public_transport_falls_back_to_any_stop(tmp_path: Path) -> None:
    """Without a frequent-service share the report shows access to any stop,
    as legacy does (``_utils.py`` :834-860)."""
    values = {k: v for k, v in REGION_VALUES.items() if "freq_20" not in k}
    context = build_context(
        open_generation_snapshot(write_snapshot(tmp_path, values)),
        las_palmas_template(),
    )
    assert (
        context.stats.public_transport,
        context.stats.public_transport_frequent,
    ) == (90.0, False)
    assert context.access_profile[5].value is None  # labelled "not evaluated"
    transport = context.maps["public_transport"]
    assert (transport.data_min, transport.data_max) == (4.0, 144.0)  # pt_any's values


def test_imagery_comes_from_the_caller(tmp_path: Path) -> None:
    calls = []

    def imagery(windows: Any, crs: str) -> list[ReportBasemap]:
        calls.append((crs, [greyscale for _, greyscale in windows]))
        return [
            ReportBasemap(jpeg=b"\xff\xd8 %d" % i, attribution="Imagery")
            for i in range(len(windows))
        ]

    context = build_context(
        open_generation_snapshot(write_snapshot(tmp_path, REGION_VALUES)),
        las_palmas_template(),
        imagery=imagery,
    )
    # every window asked for at once: the maps' in grey, the study region's in colour
    assert calls == [("EPSG:5635", [True] * 5 + [False])]
    assert context.study_region is not None
    drawn = [*context.maps.values(), context.study_region]
    assert [m.basemap.jpeg for m in drawn if m.basemap] == [
        b"\xff\xd8 %d" % i for i in range(6)
    ]


def test_the_values_are_those_of_the_projects_network(tmp_path: Path) -> None:
    """A snapshot carries every mode the project computed; the report prints
    the configured one's."""
    snapshot = open_generation_snapshot(write_snapshot(tmp_path, REGION_VALUES))
    project = las_palmas_template()
    cycling = project.model_copy(
        update={
            "street_network": project.street_network.model_copy(
                update={"profile": "cycling"}
            )
        }
    )
    assert build_context(snapshot, cycling).stats.walkability_above_median is None
    assert result_set_ids(snapshot, "cycling") == []
    assert result_set_ids(snapshot, MODE) == [RESULT_SET]


def _boundaries(tmp_path: Path) -> str:
    """Three named squares side by side, 0.01° wide, in a GeoPackage: the
    format GDAL answers in SQLite. ``pop`` is missing for the third, ``code`` is
    a number column and ``other`` a text one."""
    import geopandas as gpd

    path = tmp_path / "boundaries.gpkg"
    gpd.GeoDataFrame(
        {
            "name": ["inner", "outer", "it's"],
            "pop": [10.0, 20.0, None],
            "code": [0, 2, 2],
            "other": ["inner", "x", "y"],
        },
        geometry=[shapely.box(x, 0, x + 0.01, 0.01) for x in (0, 0.01, 0.02)],
        crs="EPSG:4326",
    ).to_file(path, layer="boundaries", driver="GPKG")
    return str(path)


def _squares(layer: Any) -> tuple[int, int]:
    """Which squares a layer covers, as (first, last) of 0, 1, 2."""
    x_min, _, x_max, _ = layer.bounds
    return round(x_min / 1113.19), round(x_max / 1113.19) - 1


@pytest.mark.parametrize(
    ("where", "squares"),
    [
        ('name == "inner"', (0, 0)),  # the region file's grammar
        # Legacy's boundary filters went to ``ogr2ogr -where``, and this one went
        # to GDAL until SEC-3b, so a project may hold one in GDAL's grammar. Its
        # comparisons translate one to one (SQL's ``''`` included) and still
        # select the same features, without GDAL seeing them.
        ("name = 'inner'", (0, 0)),
        ("name = 'inner' OR name = 'outer'", (0, 1)),
        ("name <> 'inner' and NOT name = 'it''s'", (1, 1)),
        ("name IN ('outer', 'it''s')", (1, 2)),
        ("name = 'it''s'", (2, 2)),
        # The third square has no ``pop`` (NaN, as pyogrio reads a gap in a
        # number column): an ordering comparison neither selects it nor fails.
        ("pop > 15", (1, 1)),
        ("pop < 15", (0, 0)),
    ],
)
def test_a_boundary_filter_selects(
    tmp_path: Path, where: str, squares: tuple[int, int]
) -> None:
    assert (
        _squares(to_metric_layer(_boundaries(tmp_path), where, "EPSG:3857")) == squares
    )


@pytest.mark.parametrize(
    "where",
    [
        # Both ran as SQL inside the GeoPackage: the filter went to GDAL verbatim.
        "(SELECT count(*) FROM sqlite_master) > 0",
        "name IN (SELECT name FROM boundaries)",
        # Beyond the comparisons, GDAL's grammar is refused, saying why.
        "name LIKE 'in%'",
        "upper(name) = 'INNER'",
    ],
)
def test_a_boundary_filter_is_not_sql(tmp_path: Path, where: str) -> None:
    """``reporting.boundary_layers.*.where`` is project config, so anyone who
    can edit a project writes it. It is the region file's filter, not SQL."""
    with pytest.raises(ValueError, match="where filter"):
        to_metric_layer(_boundaries(tmp_path), where, "EPSG:3857")


@pytest.mark.parametrize(
    ("where", "kind"),
    [
        # ``frame.query`` took a bare number column as row labels: rows 0, 2, 2.
        ("code", "not_a_condition"),
        ("pop", "not_a_condition"),
        # a number or a text as an operand of and/or: pandas took it bitwise or
        # by truthiness
        ("code and pop > 5", "not_a_condition"),
        ("pop > 5 and name", "not_a_condition"),
        ("name in [other]", "syntax"),
        ("missing == 1", "unknown_column"),
        ("name == 'nowhere'", "matched_nothing"),
        ("name = 'nowhere'", "matched_nothing"),  # GDAL's grammar, respelled
    ],
)
def test_a_boundary_filter_is_refused_as_a_region_files_is(
    tmp_path: Path, where: str, kind: str
) -> None:
    """The boundary layer's filter is evaluated as a region file's is, and
    refused alike, naming the setting, the filter as written and the file."""
    path = _boundaries(tmp_path)
    with pytest.raises(WhereError) as refused:
        to_metric_layer(path, where, "EPSG:3857")
    assert refused.value.kind == kind
    message = str(refused.value)
    assert message.startswith("report boundary layer: where filter")
    assert repr(where) in message
    if kind != "syntax":
        assert repr(path) in message


def test_a_report_names_the_configured_boundary_layer_it_refuses(
    tmp_path: Path,
) -> None:
    """In the report phase the file read is a staged copy, gone once the report
    is: a refusal names the setting and the file as configured instead."""
    snapshot = open_generation_snapshot(write_snapshot(tmp_path, REGION_VALUES))
    project = las_palmas_template()
    layers = dict(project.reporting.boundary_layers)
    urban = layers["urban"].model_copy(update={"where": "no_such_column == 1"})
    layers["urban"] = urban
    project = project.model_copy(
        update={
            "reporting": project.reporting.model_copy(
                update={"boundary_layers": layers}
            )
        }
    )
    staged = tmp_path / "staged"
    staged.mkdir()

    def local_path(path: str, field: str) -> str:  # the phase's sandbox, in short
        from ghsci.bundled_data import resolve_source_locator

        copy = staged / Path(path).name
        copy.write_bytes(Path(resolve_source_locator(path)).read_bytes())
        return str(copy)

    with pytest.raises(WhereError) as refused:
        build_context(snapshot, project, local_path=local_path)
    message = str(refused.value)
    assert message.startswith("reporting.boundary_layers.urban.where: where filter")
    assert repr(urban.path) in message
    assert str(staged) not in message


def test_a_boundary_filter_is_refused_before_the_file_is_read(tmp_path: Path) -> None:
    with pytest.raises(WhereError) as refused:
        to_metric_layer(str(tmp_path / "absent.gpkg"), "name in [other]", "EPSG:3857")
    assert refused.value.kind == "syntax"


def test_a_boundary_filter_is_not_evaluated_by_pandas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pandas as pd

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("pandas evaluated the filter")

    for name in ("query", "eval"):
        monkeypatch.setattr(pd.DataFrame, name, refused)
    monkeypatch.setattr(pd, "eval", refused)
    layer = to_metric_layer(_boundaries(tmp_path), "name = 'outer'", "EPSG:3857")
    assert _squares(layer) == (1, 1)


HEAT_SLUGS = (
    "grid_green_cover_pct",
    "pct_access_500m_large_public_green_space_score",
    "urban_heat_guhvi_class",
)
HEAT_SET = "0192f0a0-0000-7000-8000-00000000000c"


def _with_heat(root: Path, *, lst_computed: bool = True) -> Path:
    """The snapshot, with the green and heat results, the season's observations and
    the grid layer ``lst_c``: 31, 32, ... on the scoped cells, none on the first, and
    99 on the one in the buffer. Its grid indicator is a step with no stored rows.
    Without ``lst_computed`` the city's temperature is not computed, its data loaded."""
    write_snapshot(root, REGION_VALUES)
    directory = root / "snapshots" / GENERATION
    with spatial_session() as con:
        rows = [
            (cell, slug, RESULT_SET, 1.0 + (n % 5))
            for n, cell in enumerate(sorted(_cells()))
            for slug in HEAT_SLUGS
        ] + [
            (REGION_ID, "green_cover_pct", RESULT_SET, 19.8),
            (
                REGION_ID,
                "pop_pct_access_500m_large_public_green_space_score",
                RESULT_SET,
                42.3,
            ),
            (
                REGION_ID,
                "pop_pct_urban_heat_guhvi_class_5_most_vulnerable",
                RESULT_SET,
                17.6,
            ),
        ]
        if lst_computed:
            rows.append(
                (REGION_ID, "pop_urban_heat_land_surface_temp_c", HEAT_SET, 36.4)
            )
        extra = ", ".join(
            f"('{f}', '{s}', '{MODE}', '{i}', {v}::DOUBLE)" for f, s, i, v in rows
        )
        path = directory / "indicator_results.parquet"
        con.execute(
            f"COPY (SELECT * FROM read_parquet('{path}') UNION ALL "  # noqa: S608
            f"SELECT * FROM (VALUES {extra})) "
            f"TO '{directory / 'all.parquet'}' (FORMAT PARQUET)"
        )
        (directory / "all.parquet").replace(path)
        first, *others, buffer = sorted(_cells())
        temperatures = [(first, None), (buffer, 99.0)] + [
            (cell, 30.0 + n) for n, cell in enumerate(others, start=1)
        ]
        _write_observations(
            con,
            directory,
            [*SEASON, *((cell, "lst_c", t, None) for cell, t in temperatures)],
        )
    return root


def test_the_green_and_heat_pages_are_the_projects_own(tmp_path: Path) -> None:
    context = build_context(
        open_generation_snapshot(_with_heat(tmp_path)), las_palmas_template()
    )
    assert {
        "green_cover",
        "green_space_access",
        "land_surface_temperature",
        "heat_vulnerability",
    } <= set(context.maps)
    stats = context.stats
    assert (stats.green_cover, stats.green_space_access) == (19.8, 42.3)
    assert stats.heat_most_vulnerable == 17.6
    # the observation is the day after the season
    assert (stats.hot_season_start, stats.hot_season_end) == (
        "2025-07-01",
        "2025-10-31",
    )
    assert "Urban Climate" in context.citations.imagery
    assert "Geographical Analysis" in context.citations.imagery
    # green's scenes come from Earth Engine or Earth Search: the credit fits both
    green, heat = context.citations.imagery.split("; Turner R, Higgs C, Sun C")
    assert green.endswith("contains modified Copernicus Sentinel data")


def test_lst_map_drawn_from_grid_layer(tmp_path: Path) -> None:
    """Of the scoped cells the layer has a value on, with the city figure's result
    set, which the layer's values feed, as the map's lineage."""
    snapshot = open_generation_snapshot(_with_heat(tmp_path))
    lst = build_context(snapshot, las_palmas_template()).maps[
        "land_surface_temperature"
    ]
    # 16 cells: the first has no value, the last (99) is in the buffer
    assert (lst.data_min, lst.data_max, lst.criteria) == (31.0, 44.0, None)
    assert result_set_ids(snapshot, MODE) == [RESULT_SET, HEAT_SET]


def test_no_lst_map_when_the_project_did_not_compute_it(tmp_path: Path) -> None:
    """Not computed, with its data loaded: no map, no
    season and no credit, and the rest of the report as it was."""
    on, off = (
        build_context(
            open_generation_snapshot(
                _with_heat(tmp_path / str(computed), lst_computed=computed)
            ),
            las_palmas_template(),
        )
        for computed in (True, False)
    )
    assert set(on.maps) - set(off.maps) == {"land_surface_temperature"}
    assert (off.stats.hot_season_start, off.stats.hot_season_end) == ("", "")
    assert "Urban Climate" not in off.citations.imagery
    assert off.stats.heat_most_vulnerable == 17.6


def test_only_large_green_open_spaces_are_drawn() -> None:
    def space(feature_id: str, area_ha: float) -> SimpleNamespace:
        return SimpleNamespace(
            id=feature_id,
            geometry_wkb_hex=shapely.box(0, 0, 1, 1).wkb_hex,
            attributes_json={"area_ha": area_ha},
        )

    flag = SimpleNamespace(
        feature_id="big", attribute_key="ndvi_green", value_numeric=1.0
    )
    brown = SimpleNamespace(
        feature_id="brown", attribute_key="ndvi_green", value_numeric=0.0
    )
    small = SimpleNamespace(
        feature_id="small", attribute_key="ndvi_green", value_numeric=1.0
    )
    backend = SimpleNamespace(
        observation=SimpleNamespace(
            list_current_observations=lambda **_: [flag, brown, small]
        ),
        feature=SimpleNamespace(
            list_current_features=lambda **_: [
                space("big", 2.0),
                space("brown", 2.0),
                space("small", 0.5),
            ]
        ),
    )
    assert len(large_green_spaces(backend)) == 1


# two areas side by side over the cells, and their figures
AREAS = {
    "area-west": shapely.box(WEST, SOUTH, WEST + 2 * STEP, SOUTH + 4 * STEP),
    "area-east": shapely.box(WEST + 2 * STEP, SOUTH, WEST + 4 * STEP, SOUTH + 4 * STEP),
}
AREA_SET = "0192f0a0-0000-7000-8000-00000000000b"
AREA_VALUES = {
    "area_pop_per_sqkm": (1000.0, 3000.0),
    "area_population": (600.0, 400.0),
}


def _with_areas(
    root: Path,
    *,
    overlaps: bool = False,
    region_population: float = 1000.0,
    unvalued: frozenset[tuple[str, str]] = frozenset(),
) -> Path:
    """The snapshot, with the custom areas' layer and their results; none for the
    ``unvalued`` (area, slug) pairs."""
    write_snapshot(root, REGION_VALUES | {"region_population": region_population})
    directory = root / "snapshots" / GENERATION
    figures = {slug: (10.0 + k, 20.0 + k) for k, slug in enumerate(AREA_MAPS.values())}
    figures |= AREA_VALUES
    rows = [
        (area, slug, pair[n])
        for slug, pair in figures.items()
        for n, area in enumerate(AREAS)
        if (area, slug) not in unvalued
    ]
    with spatial_session() as con:
        values = ", ".join(
            f"('{i}', ST_GeomFromText('{g.wkt}'), '{json.dumps(overlaps)}')"
            for i, g in AREAS.items()
        )
        write_geoparquet(
            con,
            select_sql="SELECT col0 AS id, NULL::VARCHAR AS name, "  # noqa: S608
            f"col2 AS file_overlaps, col1 AS geometry FROM (VALUES {values})",
            output_path=directory / "custom_area.parquet",
        )
        extra = ", ".join(f"('{f}', '{s}', '{MODE}', {v}::DOUBLE)" for f, s, v in rows)
        path = directory / "indicator_results.parquet"
        con.execute(
            f"COPY (SELECT * FROM read_parquet('{path}') UNION ALL "  # noqa: S608
            f"SELECT col0, col1, col2, '{AREA_SET}', col3 FROM (VALUES {extra})) "
            f"TO '{directory / 'all.parquet'}' (FORMAT PARQUET)"
        )
        (directory / "all.parquet").replace(path)
        # the hot season the temperature map is of
        _write_observations(con, directory, SEASON)
    manifest = json.loads((directory / "manifest.json").read_text())
    manifest["files"]["custom_area.parquet"] = {}
    (directory / "manifest.json").write_text(json.dumps(manifest))
    return root


def _by_areas(report_by_areas: bool = True) -> Any:
    project = las_palmas_template()
    areas = CustomAreasConfig(path="areas.gpkg", report_by_areas=report_by_areas)
    return project.model_copy(update={"custom_areas": areas})


def test_build_context_draws_areas_when_reporting_by_areas(tmp_path: Path) -> None:
    context = build_context(
        open_generation_snapshot(_with_areas(tmp_path)), _by_areas()
    )
    assert set(context.maps) == {*MAPS, *GRID_LAYER_MAPS}
    assert all(drawn.by_areas for drawn in context.maps.values())
    density = context.maps["population_density"]
    assert (density.data_min, density.data_max) == (1000.0, 3000.0)
    # an area's gross density is not a neighbourhood's: no 25-city target
    assert all(drawn.criteria is None for drawn in context.maps.values())
    assert context.areas is not None
    assert (
        context.areas.count,
        context.areas.adds_up,
        context.areas.shortfall,
        context.areas.areas_population,
        context.areas.region_population,
    ) == (2, True, None, 1000.0, 1000.0)


def _edges(svg: str) -> str:
    """The areas' outlines: the one white path ``map_svg`` draws over the fills."""
    start = svg.index('<path fill="none" stroke="#ffffff"')
    return svg[start : svg.index("/>", start)]


def test_an_area_without_a_value_is_outlined_and_hatched(tmp_path: Path) -> None:
    """An area with no value is no hole in the city: outlined and hatched, and outside the map's data range."""
    full = build_context(
        open_generation_snapshot(_with_areas(tmp_path / "full")), _by_areas()
    ).maps["population_density"]
    snapshot = open_generation_snapshot(
        _with_areas(
            tmp_path / "gap",
            unvalued=frozenset({("area-east", AREA_MAPS["population_density"])}),
        )
    )
    drawn = build_context(snapshot, _by_areas()).maps["population_density"]
    assert _edges(drawn.svg) == _edges(full.svg)
    assert drawn.svg.count('<path fill="#') == 1  # the valued area's
    assert f'<path fill="{F.NO_DATA_FILL}"' in drawn.svg
    alone = F.report_map(
        "population_density",
        [(shapely.box(0, 0, 1, 1), 1000.0)],
        None,
        by_areas=True,
    )
    assert (drawn.data_min, drawn.data_max) == (alone.data_min, alone.data_max)


def test_a_grid_map_draws_only_its_valued_cells(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A report by grid cells is as it was: a cell without a value is not drawn."""
    passed: dict[str, list[float]] = {}
    report_map = F.report_map

    def spy(name: str, cells: Any, *args: Any, **kwargs: Any) -> Any:
        cells = list(cells)
        passed[name] = [v for _, v in cells]
        return report_map(name, cells, *args, **kwargs)

    monkeypatch.setattr(F, "report_map", spy)
    build_context(
        open_generation_snapshot(_with_areas(tmp_path)),
        _by_areas(report_by_areas=False),
    )
    assert passed
    assert all(math.isfinite(v) for values in passed.values() for v in values)


def test_unknown_totals_neither_add_up_nor_fall_short(tmp_path: Path) -> None:
    """A city total not computed: the areas claim nothing either way."""
    snapshot = open_generation_snapshot(
        _with_areas(tmp_path, region_population=math.nan)
    )
    context = build_context(snapshot, _by_areas())
    assert context.areas is not None
    assert (context.areas.adds_up, context.areas.shortfall) == (False, None)


def test_overlapping_areas_are_drawn_as_outlines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn: dict[str, bool] = {}
    report_map = F.report_map

    def spy(name: str, *args: Any, **kwargs: Any) -> Any:
        drawn[name] = kwargs["overlapping"]
        return report_map(name, *args, **kwargs)

    monkeypatch.setattr(F, "report_map", spy)
    for overlaps in (True, False):
        snapshot = open_generation_snapshot(
            _with_areas(tmp_path / str(overlaps), overlaps=overlaps)
        )
        build_context(snapshot, _by_areas())
        assert set(drawn.values()) == {overlaps}


@pytest.mark.parametrize(
    ("overlaps", "shortfall"), [(True, "overlap"), (False, "edge_slivers")]
)
def test_more_residents_in_the_areas_than_in_the_city(
    tmp_path: Path, overlaps: bool, shortfall: str
) -> None:
    """A file not flagged as overlapping (under the 10 m width rule) has thin
    slivers along shared edges."""
    snapshot = open_generation_snapshot(
        _with_areas(tmp_path, overlaps=overlaps, region_population=800.0)
    )
    context = build_context(snapshot, _by_areas())
    assert context.areas is not None and context.areas.shortfall == shortfall


def test_the_areas_say_why_they_fall_short_of_the_city(tmp_path: Path) -> None:
    """Short of the city's people: under legacy GHSCI 4.16 its whole border cells
    hold people no area does; otherwise the areas leave part of it out. The
    methodology is the one the results were computed with, not the project's now."""
    snapshot = open_generation_snapshot(_with_areas(tmp_path, region_population=1200.0))

    def shortfall(computed_with: str | None, project_now: str) -> str | None:
        project = _by_areas().model_copy(update={"methodology": project_now})
        context = build_context(snapshot, project, methodology=computed_with)
        assert context.areas is not None
        return context.areas.shortfall

    assert shortfall("legacy_v4_16", "legacy_v0") == "border_cells_whole"
    assert shortfall("legacy_v0", "legacy_v4_16") == "partial"
    assert shortfall(None, "legacy_v4_16") == "partial"  # as the API: none, no claim


def test_results_methodology_is_the_one_the_city_population_records(
    tmp_path: Path,
) -> None:
    """Read from the result set of the city's population, as "About these figures"
    reads each set (``recorded_methodology``); None without one."""
    snapshot = open_generation_snapshot(_with_areas(tmp_path, region_population=1200.0))
    asked: list[str] = []

    def result_set(set_id: Any) -> Any:
        asked.append(str(set_id))
        return SimpleNamespace(
            lineage_json={
                "methodology": methodology_identity(resolve_methodology("legacy_v4_16"))
            },
            parameters_json={"methodology": "legacy_v4_16"},
        )

    assert results_methodology(snapshot, MODE, result_set) == "legacy_v4_16"
    assert asked == [RESULT_SET]
    assert results_methodology(snapshot, "cycling", result_set) is None


def test_build_context_falls_back_to_grid_without_published_areas(
    tmp_path: Path,
) -> None:
    snapshot = open_generation_snapshot(write_snapshot(tmp_path, REGION_VALUES))
    context = build_context(snapshot, _by_areas())
    assert context.areas is None
    assert not any(drawn.by_areas for drawn in context.maps.values())
    assert context == build_context(snapshot, las_palmas_template())


def test_grid_report_unchanged(tmp_path: Path) -> None:
    """A project that does not report by areas gets today's report, whether or
    not its snapshot holds areas."""
    today = build_context(
        open_generation_snapshot(write_snapshot(tmp_path / "today", REGION_VALUES)),
        las_palmas_template(),
    )
    with_areas = open_generation_snapshot(_with_areas(tmp_path / "areas"))
    assert build_context(with_areas, _by_areas(False)) == today
    assert report_settings_identity(_by_areas(False)) == report_settings_identity(
        las_palmas_template()
    )


def test_the_report_identity_names_an_accepted_distortion_only_when_on() -> None:
    project = las_palmas_template()

    def of(metric_crs: MetricCRS) -> object:
        changed = project.model_copy(update={"metric_crs": metric_crs})
        return report_settings_identity(changed)["metric_crs"]

    assert of(MetricCRS(id="EPSG:32628")) == {"id": "EPSG:32628"}
    assert of(MetricCRS(id="EPSG:5635", accept_distortion=True)) == {
        "id": "EPSG:5635",
        "accept_distortion": True,
    }


def test_one_predicate_decides_a_report_by_areas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report's identity, the graph's links and the drawn maps all ask
    ``reports_by_areas``: overriding it alone turns all three off."""
    from ghsci.assets.graph import REPORT, indicator_node, project_graph
    from ghsci.reports import build

    project = _by_areas()
    snapshot = open_generation_snapshot(_with_areas(tmp_path))
    area = indicator_node("area_population")
    assert report_settings_identity(project) == report_settings_identity(
        las_palmas_template()
    ) | {"custom_areas_report": True}
    assert all(
        drawn.by_areas for drawn in build_context(snapshot, project).maps.values()
    )
    assert area in project_graph(project).parents[REPORT]

    monkeypatch.setattr(build, "reports_by_areas", lambda _project: False)
    assert "custom_areas_report" not in report_settings_identity(project)
    # Every report is drawn again in the web maps' classes.
    assert report_settings_identity(project)["version"] == 4
    assert not any(
        drawn.by_areas for drawn in build_context(snapshot, project).maps.values()
    )
    assert area not in project_graph(project).parents[REPORT]


def test_a_grid_report_keeps_its_lineage(tmp_path: Path) -> None:
    """The areas' result sets are a report's inputs only when it draws them."""
    snapshot = open_generation_snapshot(_with_areas(tmp_path))
    assert result_set_ids(snapshot, MODE) == [RESULT_SET]
    assert result_set_ids(snapshot, MODE, by_areas=True) == [RESULT_SET, AREA_SET]


def test_a_result_sets_methodology_is_the_one_it_records() -> None:
    """The report and the area summary read it alike: the stamped identity, else the
    parameters (an absent key means ``legacy_v0``); none without a set."""
    from uuid import uuid4

    from ghsci.indicators.methodology import result_set_methodology

    stamped = SimpleNamespace(
        lineage_json={
            "methodology": methodology_identity(resolve_methodology("legacy_v4_16"))
        },
        parameters_json={},
    )
    old = SimpleNamespace(lineage_json=None, parameters_json={})
    assert result_set_methodology(uuid4(), lambda _: stamped) == "legacy_v4_16"
    assert result_set_methodology(str(uuid4()), lambda _: old) == "legacy_v0"
    assert result_set_methodology(None, lambda _: stamped) is None


@pytest.mark.parametrize("method", ["legacy_ee", "legacy_open"])
def test_the_report_credits_heat_by_the_run_s_method(method: str) -> None:
    """The heat map's caption credits the copies the run read, not both methods'."""
    from ghsci.catalog.imagery_datasets import heat_citation
    from ghsci.reports.build import imagery_credits

    (heat,) = imagery_credits({"land_surface_temperature"}, method)
    assert heat_citation(method)["attribution"] in heat
    assert "Urban Climate 2025" in heat
    assert ("GRDI v1" in heat) == (method == "legacy_open")
    assert ("GUHVI assets" in heat) == (method == "legacy_ee")
    assert imagery_credits(set(), method) == []
