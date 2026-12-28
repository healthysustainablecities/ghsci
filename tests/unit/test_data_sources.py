"""Tier 2 — the rows of the Data page (``catalog.data_sources``)."""

from __future__ import annotations

from typing import Any

import pytest

import ghsci.indicators.builtins  # noqa: F401  (registers the indicators)
from ghsci.catalog.data_sources import ROLE_TOPICS, DataSource, data_sources
from ghsci.catalog.imagery_datasets import (
    EARTH_ENGINE_LANDSAT,
    EARTH_ENGINE_SENTINEL2,
    HEAT_DATASETS,
    LAYER_DATASETS,
)
from ghsci.indicators._metric_labels import Topic
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.metrics import published_metrics
from ghsci.indicators.registry import indicator_registry

pytestmark = pytest.mark.unit

_ALL = {topic.value for topic in Topic}
_AT = "2026-12-17T09:52:25Z"
_WORLDPOP = {"certified": True, "dataset_id": "worldpop_r2025a"}


def _entry(role: str, sources: Any = None, **fields: Any) -> dict[str, Any]:
    return {
        "role": role,
        "dataset": {"title": role},
        "completed_at": _AT,
        "sources": sources,
        "parameters": {},
        "details": {},
        "files": [],
        "raw_asset": None,
        "standardized_asset": None,
    } | fields


def _source(uri: str = "upload", **fields: Any) -> dict[str, Any]:
    return {"source_uri": uri, "resolved_at": _AT, "metadata": {}} | fields


def _file(name: str, sha256: str, kind: str = "geotiff") -> dict[str, Any]:
    return {"name": name, "format": kind, "sha256": sha256, "size_bytes": 10}


def _rows(
    *entries: dict[str, Any], settings: Any = None, computed: Any = _ALL
) -> list[DataSource]:
    """The rows but the walkability reference, which every project has."""
    found = data_sources({"inputs": list(entries)}, settings or {}, computed)
    return [row for row in found if not row.paper]


def _read_by(slug: str, seen: set[str]) -> set[str]:
    """The roles whose data the indicator ``slug`` reads, at any depth."""
    if slug in seen:
        return set()
    seen.add(slug)
    spec = {s.slug: s for s in indicator_registry.all_specs()}[slug]
    roles: set[str] = set()
    for item in spec.inputs.values():
        if isinstance(item, IndicatorResultInput):
            roles |= _read_by(item.dependency_indicator_slug, seen)
            continue
        feature = getattr(item, "feature_type_slug", None)
        key = str(getattr(item, "attribute_key", None))
        if key == "population_total":
            roles.add("raster_grid")
        elif key in ("ndvi_green", "green_share", "ndvi_mean"):
            roles.add("ndvi_year")
        elif key == "lst_c" or key.startswith("legacy_"):
            roles |= {"urban_heat", "heat_season"}
            roles |= {"landsat_hot_season", "s2_hot_season"}
        elif feature == "benchmark":
            roles.add("reference")
        elif feature == "pt_stop":
            roles.add("gtfs")
        if feature in ("network", "poi", "open_space", "sample_point"):
            roles.add("osm")
    return roles


def test_each_source_is_listed_under_the_topics_that_read_it() -> None:
    read: dict[str, set[str]] = {role: set() for role in ROLE_TOPICS}
    for metric in published_metrics():
        for grain in metric.grains:
            for role in _read_by(grain.slug, set()):
                read[role].add(metric.topic)
    assert read == {role: {t.value for t in ts} for role, ts in ROLE_TOPICS.items()}


def test_a_population_product_is_cited_with_its_doi_and_its_file() -> None:
    [row] = _rows(
        _entry(
            "raster_grid",
            {"": _source("https://data.worldpop.org/x.tif")},
            details={
                "population_source": _WORLDPOP
                | {"fetch": {"year": 2025, "projection": True, "release": "R2025A"}}
            },
            files=[_file("esp_2025.tif", "ab" * 32)],
        )
    )
    assert (row.name, row.release) == ("WorldPop population, 100 m", "R2025A")
    assert row.page_url == "https://doi.org/10.5258/SOTON/WP00839"
    assert "WP00839" in row.citations[0]
    assert [licence.name for licence in row.licences] == ["CC BY 4.0"]
    assert (row.periods[0].describes, row.periods[0].projection) == ("2025", True)
    assert row.files[0].model_dump() == {
        "name": "esp_2025.tif",
        "format": "GeoTIFF",
        "size_bytes": 10,
        "sha256": "ab" * 32,
    }


def test_an_upload_goes_by_its_own_name_and_says_only_what_is_known() -> None:
    declared = {"title": "Operator raster", "certification_kind": "operator_declared"}
    settings = {
        "population": {
            "metadata": {
                "title": "City census",
                "attribution": "City census",
                "license": "Unknown",
                "citations": ["census 2021.tif"],
            }
        }
    }
    [row] = _rows(
        _entry(
            "raster_grid",
            {"": _source(content_sha256="ab" * 32)},
            details={"allocation_manifest": {"certification": declared}},
            files=[_file("staged_x1.tif", "ab" * 32)],
        ),
        settings=settings,
    )
    assert row.name == "City census"
    # A file's name is not a citation, the source's own name not a credit, a staged
    # copy's not a file name.
    assert (row.licences, row.citations, row.credit) == ([], [], None)
    assert (row.page_url, row.publisher, row.files[0].name) == (None, None, None)
    assert row.files[0].sha256 == "ab" * 32


def test_an_upload_under_a_products_preset_is_not_cited_as_that_product() -> None:
    settings = {
        "population": {
            "preset": "ghs_pop_2023a",
            "metadata": {
                "title": "GHS-POP 2023A",
                "attribution": "© European Commission JRC",
                "license": "CC-BY-4.0",
                "citations": ["Schiavina M. (2023): GHS-POP R2023A."],
            },
        }
    }
    unproven = {"dataset_id": "ghsl_ghs_pop_r2023a", "certified": False}
    [row] = _rows(
        _entry(
            "raster_grid",
            {"": _source()},
            details={"population_source": unproven},
        ),
        settings=settings,
    )
    assert row.name == "Uploaded population raster"
    assert (row.licences, row.citations, row.credit) == ([], [], None)


def test_a_population_kept_from_an_unrecorded_run_is_still_named_and_credited() -> None:
    slot = "See ingestion-run allocation manifest"
    [row] = _rows(
        _entry(
            "raster_grid",
            dataset={"title": "Population slot", "license": slot, "attribution": slot},
            details={"population_source": _WORLDPOP},
        )
    )
    assert row.name == "WorldPop population, 100 m"
    assert [licence.name for licence in row.licences] == ["CC BY 4.0"]


def test_a_licence_or_citation_stated_twice_is_listed_once() -> None:
    from ghsci.catalog.data_sources import _licences, _works

    assert [x.name for x in _licences("CC-BY-4.0; ODbL-1.0; CC-BY-4.0")] == [
        "CC BY 4.0",
        "ODbL 1.0",
    ]
    assert _works(["Boeing G. (2022).", "Boeing G. (2022)."]) == ["Boeing G. (2022)."]


def test_each_timetable_has_its_own_row_file_and_no_private_address() -> None:
    link = "https://operator.example/secret-path/gtfs.zip"
    settings = {
        "gtfs": [
            {
                "params": {"source_path": "/srv/a.zip"},
                "metadata": {
                    "title": "Buses",
                    "attribution": "City operator",
                    "license": "Not stated: see notes",
                    "citations": ["Milan · Lombardy · IT"],
                    "source_url": "http://operator.example/gtfs.zip",
                },
            },
            {
                "params": {
                    "fetch": {"provider": "url", "feed_id": "link-1", "url": link}
                },
                "metadata": {"title": "Buses", "citations": [link]},
            },
            {
                "params": {
                    "fetch": {"provider": "mobility_database", "feed_id": "mdb-9"}
                },
                "metadata": {
                    "title": "Trains",
                    "license": "ODbL-1.0",
                    "citations": ["https://mobilitydatabase.org/feeds/gtfs/mdb-9"],
                },
            },
        ]
    }
    rows = _rows(
        _entry(
            "gtfs",
            {
                "upload:0": _source("upload:0", content_sha256="aa"),
                "link-1": _source(link, content_sha256="bb"),
                "mdb-9": _source("mobility_database:mdb-9", content_sha256="cc"),
            },
            files=[
                _file("gtfs.zip", "bb", "gtfs.zip"),
                _file("mdb-9.zip", "cc", "gtfs.zip"),
                _file("staged_1.zip", "aa", "gtfs.zip"),
            ],
        ),
        settings=settings,
    )
    # Two of one name stay two.
    assert sorted(r.name for r in rows) == ["Buses", "Buses", "Trains"]
    by_sha = {row.files[0].sha256: row for row in rows}
    assert by_sha["aa"].credit == "City operator"
    # a place is no citation, a download no page, a feed's number no version
    assert (by_sha["aa"].licences, by_sha["aa"].citations) == ([], [])
    assert (by_sha["aa"].page_url, by_sha["cc"].release) == (None, None)
    assert by_sha["cc"].page_url == "https://mobilitydatabase.org/feeds/gtfs/mdb-9"
    assert by_sha["cc"].licences[0].name == "ODbL 1.0"
    assert all("secret-path" not in row.model_dump_json() for row in rows)


def test_openstreetmap_names_its_extract_and_not_the_server_folder() -> None:
    [row] = _rows(
        _entry(
            "osm",
            {
                "": _source(
                    "https://download.geofabrik.de/x.osm.pbf",
                    content_sha256="ab" * 32,
                    metadata={"extract_source": "Geofabrik"},
                )
            },
            raw_asset={
                "original_name": "x.osm.pbf",
                "path": "/srv/x.osm.pbf",
                "metadata_json": {"format": "osm.pbf"},
            },
            standardized_asset={
                "metadata_json": {"prepared_osm": {"path": "/srv/p", "input_bytes": 5}}
            },
        )
    )
    assert (row.read_through, row.credit is not None) == ("Geofabrik", True)
    assert (row.files[0].name, row.files[0].size_bytes) == ("x.osm.pbf", 5)
    assert "/srv/" not in row.model_dump_json()


def test_a_dataset_two_steps_read_is_one_row_with_both_periods() -> None:
    ee = {"method": "legacy_ee"}
    season = {"start": "2026-05-01", "end": "2026-09-01"}
    [row] = _rows(
        _entry(
            "s2_hot_season",
            {"": _source(metadata={"season": season, "scene_ids": ["a", "b"]})},
            details=ee,
        ),
        _entry(
            "ndvi_year",
            {"": _source(metadata={"scene_ids": ["b", "c"]})},
            details=ee | {"year": 2025},
        ),
        _entry("urban_heat", {}, details=ee),
    )
    assert row.name == "Sentinel-2 L2A"
    assert row.topics == ["access", "green_space", "urban_heat"]
    assert [(p.describes, p.hot_season) for p in row.periods] == [
        ("2025", False),
        ("2026-05-01/2026-08-31", True),
    ]
    assert (row.scenes, row.read_through) == (3, "Google Earth Engine")


def test_urban_heat_is_a_row_per_dataset_of_the_route_it_used() -> None:
    ages = {"year": 2026, "release": "R2025A"}
    rows = _rows(
        _entry(
            "urban_heat",
            {
                "age_structure/ESP": _source(metadata=ages, content_sha256="aa"),
                "age_structure/FRA": _source(metadata=ages, content_sha256="bb"),
                "lcz": _source(metadata={"version": "v3"}),
            },
            details={"method": "legacy_open"},
        )
    )
    by_name = {row.name: row for row in rows}
    assert set(by_name) == {"WorldPop age structure", "Local climate zones"}
    assert "zenodo.8419340" in by_name["Local climate zones"].citations[0]
    # a file per country, one dataset
    assert [f.sha256 for f in by_name["WorldPop age structure"].files] == ["aa", "bb"]
    assert len(by_name["WorldPop age structure"].periods) == 1


def test_only_topics_the_project_has_are_named() -> None:
    population = _entry("raster_grid", {"": _source()})
    assert _rows(population)[0].topics == [
        "city_profile",
        "access",
        "walkability",
        "density",
    ]  # no heat was read
    assert _rows(population, computed={"density"})[0].topics == ["density"]
    assert _rows(population, computed={"green_space"}) == []  # nothing uses it


def test_the_walkability_reference_is_listed_where_walkability_is() -> None:
    *_, row = data_sources({"inputs": []}, {}, _ALL)
    assert (row.paper, row.topics) == (True, ["walkability"])
    assert len(row.citations) == 2
    assert data_sources({"inputs": []}, {}, {"access"}) == []


def test_every_registered_dataset_can_be_credited() -> None:
    """A licence or a publisher asks for a citation or a credit line, and for terms."""
    for dataset in [
        *HEAT_DATASETS.values(),
        *LAYER_DATASETS.values(),
        EARTH_ENGINE_LANDSAT,
        EARTH_ENGINE_SENTINEL2,
    ]:
        assert dataset.citations or dataset.credit, dataset.title
        assert dataset.name and dataset.licence and dataset.url.startswith("https://")
