"""Tier 2 — the report's context from a published snapshot: every value the
project's own, read from a small snapshot written here (parquet + manifest, as
``spatial.snapshots`` writes them), in Las Palmas so the example project's CRS
and boundary layers apply."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import shapely

from ghsci.analytics.snapshots import open_generation_snapshot
from ghsci.reports.build import build_context, result_set_ids, to_metric_layer
from ghsci.reports.context import ReportBasemap
from ghsci.settings.examples import las_palmas_template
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
    files |= {"indicator_results.parquet": {}, "scope.parquet": {}}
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

    def imagery(extent: tuple[float, ...], crs: str, greyscale: bool) -> ReportBasemap:
        calls.append((crs, greyscale))
        return ReportBasemap(jpeg=b"\xff\xd8 frozen", attribution="Imagery")

    context = build_context(
        open_generation_snapshot(write_snapshot(tmp_path, REGION_VALUES)),
        las_palmas_template(),
        imagery=imagery,
    )
    assert calls == [("EPSG:5635", True)] * 5 + [("EPSG:5635", False)]
    assert all(m.basemap is not None for m in context.maps.values())
    assert context.study_region is not None and context.study_region.basemap is not None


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
    format GDAL answers in SQLite."""
    import geopandas as gpd

    path = tmp_path / "boundaries.gpkg"
    gpd.GeoDataFrame(
        {"name": ["inner", "outer", "it's"]},
        geometry=[shapely.box(x, 0, x + 0.01, 0.01) for x in (0, 0.01, 0.02)],
        crs="EPSG:4326",
    ).to_file(path, layer="boundaries", driver="GPKG")
    return str(path)


def _squares(layer: Any) -> tuple[int, int]:
    """Which squares a layer covers, as (first, last) of 0, 1, 2."""
    x_min, _, x_max, _ = layer.bounds
    return round(x_min / 1113.19), round(x_max / 1113.19) - 1


def test_a_boundary_filter_selects_by_the_region_grammar(tmp_path: Path) -> None:
    layer = to_metric_layer(_boundaries(tmp_path), 'name == "inner"', "EPSG:3857")
    assert _squares(layer) == (0, 0)


@pytest.mark.parametrize(
    ("where", "squares"),
    [
        ("name = 'inner'", (0, 0)),
        ("name = 'inner' OR name = 'outer'", (0, 1)),
        ("name <> 'inner' and NOT name = 'it''s'", (1, 1)),
        ("name IN ('outer', 'it''s')", (1, 2)),
        ("name = 'it''s'", (2, 2)),
    ],
)
def test_a_filter_in_gdals_comparison_grammar_still_selects(
    tmp_path: Path, where: str, squares: tuple[int, int]
) -> None:
    """Legacy's boundary filters went to ``ogr2ogr -where``, and this one went
    to GDAL until SEC-3b, so a project may hold one in GDAL's grammar. Its
    comparisons translate one to one (SQL's ``''`` included) and still select
    the same features, without GDAL seeing them."""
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
