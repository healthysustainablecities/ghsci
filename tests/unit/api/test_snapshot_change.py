"""The terms two snapshots are compared on, and the figures that come out."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import shapely
from shapely.geometry import Polygon, box

from ghsci.api.snapshot_change import (
    CityValues,
    SharedPopulation,
    broken_indicators,
    changed_settings,
    city_values,
    comparison_figures,
    shared_population,
    shared_region,
    shared_terms,
)
from ghsci.roi._geometry import densify_region, geodesic_area_km2

pytestmark = pytest.mark.unit

GHSL = {
    "provider": "ghsl",
    "variant": None,
    "year": 2020,
    "release": "R2023A",
    "dataset_id": "ghsl_ghs_pop_r2023a",
    "projection": False,
}
WORLDPOP = {
    "provider": "worldpop",
    "variant": "constrained",
    "year": 2026,
    "release": "R2025A (2015-2030)",
    "dataset_id": "worldpop_r2025a",
    "projection": None,
}


def _manifest(
    fetch: dict[str, Any] | None,
    *,
    sha256: str = "a",
    target_year: int = 2020,
    dataset_id: str | None = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {"source_path": "/upload.tif"}
    if fetch:
        params = {"fetch": {"provider": fetch["provider"]}}
        if fetch["variant"]:
            params["fetch"]["variant"] = fetch["variant"]
    return {
        "results_at": "2026-12-20T10:00:00Z",
        "settings": {
            "config": {"target_year": target_year},
            "resolved_sources": {"population": {"params": params}},
        },
        "provenance": {
            "data_preparation": {
                "inputs": [
                    {
                        "role": "raster_grid",
                        "details": {
                            "population_source": {
                                "fetch": fetch,
                                "dataset_id": dataset_id
                                or (fetch or {}).get("dataset_id"),
                            }
                        },
                    }
                ]
            }
        },
        "files": [
            {"path": f"inputs/raster_grid/{sha256:0<8}-pop.tif", "sha256": sha256}
        ],
    }


def test_two_years_of_one_release_are_compared_as_they_are() -> None:
    older, newer = _manifest(GHSL), _manifest({**GHSL, "year": 2025}, sha256="b")
    shared = shared_population(older, newer)
    assert (shared.basis, shared.fetch) == ("same_release", None)
    assert shared.years == ("2020", "2025")


def test_the_older_year_is_taken_from_the_release_of_the_newer() -> None:
    older, newer = _manifest(GHSL), _manifest(WORLDPOP, sha256="b", target_year=2026)
    shared = shared_population(older, newer)
    assert shared.basis == "newer_release"
    # The version an older snapshot names is no longer a setting.
    assert shared.fetch == {"provider": "worldpop", "year": 2020}
    # An upload of no stated year: what is compared is the year downloaded for it.
    unknown = shared_population(
        _manifest(None), _manifest(WORLDPOP, sha256="b", target_year=2026)
    )
    assert unknown.years == ("2020", "2026")


@pytest.mark.parametrize(
    ("year", "stated", "projected"),
    [(2025, False, False), (2025, True, True), (2030, None, True), (2026, None, False)],
)
def test_a_year_the_publisher_or_the_calendar_makes_a_projection(
    year: int, stated: bool | None, projected: bool
) -> None:
    newer = _manifest({**GHSL, "year": year, "projection": stated}, sha256="b")
    assert shared_population(_manifest(GHSL), newer).projected is projected


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        # GHS-POP describes every fifth year: 2025 would stand in for 2026
        (_manifest(WORLDPOP), _manifest(GHSL, sha256="b")),
        # a release this version cannot fetch any more
        (_manifest(GHSL), _manifest({**WORLDPOP, "dataset_id": "gone"}, sha256="b")),
        # WorldPop's unconstrained version, which is gone
        (
            _manifest(GHSL),
            _manifest(
                {
                    **WORLDPOP,
                    "variant": "unconstrained",
                    "dataset_id": "worldpop_unadj_2000_2020",
                },
                sha256="b",
            ),
        ),
        # two uploads nobody can tell the release of
        (_manifest(None), _manifest(None, sha256="b")),
    ],
)
def test_without_the_older_year_in_the_newer_release_the_series_breaks(
    older: dict[str, Any], newer: dict[str, Any]
) -> None:
    shared = shared_population(older, newer)
    assert (shared.basis, shared.fetch) == ("break", None)


def test_one_uploaded_file_is_one_release() -> None:
    assert shared_population(_manifest(None), _manifest(None)).basis == "same_release"


def test_the_area_compared_is_the_one_both_cover() -> None:
    city = box(0, 0, 1, 1)
    assert shared_region(city, box(0, 0, 1, 1)) == (city, 100.0)
    grown, share = shared_region(city, box(-1, -1, 1, 1))
    assert grown.equals(city)
    assert share == pytest.approx(100.0)
    part, share = shared_region(city, box(0.5, 0, 2, 1))
    assert part.equals(box(0.5, 0, 1, 1))
    assert share == pytest.approx(50.0)
    assert shared_region(city, box(1, 0, 2, 1)) == (None, 0.0)  # only an edge


def test_the_share_compared_is_of_ground_area() -> None:
    """A degree of longitude is shorter further north."""
    city, north = box(10, 60, 10.5, 60.5), box(10, 60.25, 10.5, 60.5)
    _, share = shared_region(city, north)
    assert share == pytest.approx(
        100
        * geodesic_area_km2(densify_region(north))
        / geodesic_area_km2(densify_region(city)),
        abs=1e-7,
    )
    assert share < 49.82  # 50 in degrees
    # The northernmost 1.004 millionths in degrees are under a millionth of the ground.
    trimmed = box(10, 60, 10.5, 60.5 - 0.5 * 1.004e-6)
    assert shared_region(city, trimmed) == (city, 100.0)


def test_a_boundary_off_by_a_rounding_is_the_same_area() -> None:
    """The strip between a long side and its rounded points is no area to speak of."""
    city = Polygon([(10.0, 50.0), (10.5, 50.07), (10.45, 50.4), (10.0, 50.33)])
    rounded = shapely.transform(densify_region(city), lambda xy: xy.round(9))
    assert not city.symmetric_difference(rounded).is_empty
    assert shared_region(city, rounded) == (city, 100.0)


def _values(**by_slug: float | None) -> CityValues:
    return {(None, slug): value for slug, value in by_slug.items()}


def test_revision_and_comparable_change_are_kept_apart() -> None:
    (row,) = comparison_figures(
        published=(_values(a=10.0), _values(a=20.0)),
        shared=(_values(a=14.0), _values(a=15.0)),
        broken={},
    )
    assert (row.older_published, row.older, row.newer, row.newer_published) == (
        10.0,
        14.0,
        15.0,
        20.0,
    )
    assert (row.revision, row.change) == (4.0, 1.0)
    assert row.within_revision


def test_a_broken_series_has_no_change() -> None:
    (row,) = comparison_figures(
        published=(_values(a=10.0), _values(a=20.0)),
        shared=(_values(a=10.0), _values(a=20.0)),
        broken={"a": "population"},
    )
    assert row.broken == "population"
    assert (row.older, row.revision, row.change) == (None, None, None)
    assert (row.older_published, row.newer) == (10.0, 20.0)


def test_an_indicator_only_one_side_has_shows_no_change() -> None:
    rows = comparison_figures(
        published=(_values(a=1.0), _values(b=2.0)),
        shared=(_values(a=1.0), _values(b=2.0, c=None)),
        broken={},
    )
    assert {(row.slug, row.change) for row in rows} == {("a", None), ("b", None)}


def _side(layers: dict[str, str], **settings: Any) -> dict[str, Any]:
    """A manifest with satellite layers finished by a method each, and settings."""
    return {
        "settings": {
            "config": {
                "region": {"buffer_m": 1600},
                "urban_heat": {"method": layers.get("urban_heat")},
                **settings,
            }
        },
        "provenance": {
            "data_preparation": {
                "inputs": [
                    {"role": role, "method": method, "details": {"method": method}}
                    for role, method in layers.items()
                ]
            }
        },
    }


SAME = SharedPopulation("same_release", ("2020", "2025"), projected=False)


@pytest.mark.parametrize(
    ("older", "newer", "population", "same_region", "broken"),
    [
        (_side({"ndvi_year": "a"}), _side({"ndvi_year": "a"}), SAME, True, []),
        (
            _side({"ndvi_year": "a"}),
            _side({"ndvi_year": "b"}),
            SAME,
            True,
            ["vegetation"],
        ),
        (
            _side({"ndvi_year": "a"}),
            _side({}),
            SharedPopulation("break", ("2020", None), projected=False),
            True,
            ["population"],
        ),
        (_side({"urban_heat": "a"}), _side({"urban_heat": "a"}), SAME, True, []),
        (_side({"urban_heat": "a"}), _side({"urban_heat": "b"}), SAME, True, ["heat"]),
        (_side({"urban_heat": "a"}), _side({"urban_heat": "a"}), SAME, False, ["heat"]),
        (
            _side({"urban_heat": "a"}, metric_crs={"id": "EPSG:32628"}),
            _side({"urban_heat": "a"}, metric_crs={"id": "EPSG:3035"}),
            SAME,
            True,
            ["heat"],
        ),
        (  # accepting a projection's distortion moves no cell
            _side({"urban_heat": "a"}, metric_crs={"id": "EPSG:5635"}),
            _side(
                {"urban_heat": "a"},
                metric_crs={"id": "EPSG:5635", "accept_distortion": True},
            ),
            SAME,
            True,
            [],
        ),
    ],
)
def test_layers_that_cannot_be_put_on_the_same_terms_break_the_series(
    older: dict[str, Any],
    newer: dict[str, Any],
    population: SharedPopulation,
    same_region: bool,
    broken: list[str],
) -> None:
    terms = shared_terms(
        older,
        newer,
        population=population,
        area_pct=100.0,
        same_region=same_region,
        newer_recomputed=False,
    )
    assert terms.broken == broken


def test_the_settings_that_differ_are_those_of_the_method() -> None:
    region = {"buffer_m": 1600}
    older = {"region": region, "name": "Then", "street_network": {"m": 12}}
    newer = {"region": region, "name": "Now", "street_network": {"m": 30}}
    assert changed_settings(older, newer) == ["street_network"]


def test_what_reads_the_broken_data_is_broken_and_nothing_else() -> None:
    from ghsci.settings.examples import las_palmas_2025_reference_template

    broken = broken_indicators(
        las_palmas_2025_reference_template(codename="c"), ["population"]
    )
    assert broken["region_population"] == "population"
    assert "region_area_sqkm" not in broken


def test_the_figures_read_are_the_citys_and_those_of_areas_named_once(
    tmp_path: Path,
) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    tables = {
        "scope.parquet": [
            {"feature_id": "city", "type_slug": "region"},
            {"feature_id": "north", "type_slug": "custom_area"},
        ],
        "custom_area.parquet": [
            {"id": "north", "name": "North"},
            {"id": "twin1", "name": "Twin"},
            {"id": "twin2", "name": "Twin"},
        ],
        "indicator_results.parquet": [
            {"feature_id": who, "indicator_slug": "food", "value_numeric": value}
            for who, value in (
                ("city", 1.0),
                ("north", 2.0),
                ("twin1", 3.0),
                ("c", 4.0),
            )
        ],
    }
    for name, rows in tables.items():
        pq.write_table(pa.Table.from_pylist(rows), tmp_path / name)

    assert city_values({name: tmp_path / name for name in tables}) == {
        (None, "food"): 1.0,
        ("North", "food"): 2.0,
    }
