"""Tier 2 — what a run's record says of each input's dates (``catalog.vintages``)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from ghsci.catalog.vintages import InputVintage, input_vintages

pytestmark = pytest.mark.unit

_AT = "2026-12-17T09:52:25Z"
_RETRIEVED = datetime(2026, 12, 17, 9, 52, 25, tzinfo=UTC)
_SETTINGS = {
    "population": {"metadata": {"title": "City census"}},
    "gtfs": [
        {"params": {"source_path": "/srv/a.zip"}, "metadata": {"title": "City buses"}},
        {
            "params": {"fetch": {"provider": "mobility_database", "feed_id": "mdb-9"}},
            "metadata": {"title": "Regional trains"},
        },
    ],
}


def _entry(role: str, sources: Any = None, **fields: Any) -> dict[str, Any]:
    return {
        "role": role,
        "dataset": {"title": role},
        "completed_at": "2026-12-20T10:00:00+01:00",
        "sources": sources,
        "parameters": {},
        "details": {},
        "files": [],
        "standardized_asset": None,
    } | fields


def _source(uri: str = "upload", **fields: Any) -> dict[str, Any]:
    return {"source_uri": uri, "resolved_at": _AT, "metadata": {}} | fields


def _vintages(*inputs: dict[str, Any]) -> list[InputVintage]:
    return input_vintages({"inputs": list(inputs)}, _SETTINGS)


def test_openstreetmap_is_dated_by_the_edits_it_holds() -> None:
    [osm] = _vintages(
        _entry(
            "osm",
            {
                "": _source(
                    "https://download.geofabrik.de/x-latest.osm.pbf",
                    content_sha256="ab" * 32,
                    metadata={"extract_id": "Geofabrik_x"},
                )
            },
            standardized_asset={
                "path": "/srv/osm",
                "metadata_json": {
                    "prepared_osm": {
                        "path": "/srv/x.pbf",
                        "source_replication_timestamp": "2026-12-16T20:21:02Z",
                    }
                },
            },
        )
    )
    assert osm.describes == "2026-12-16"
    assert osm.release == "Geofabrik_x"
    assert osm.retrieved_at == _RETRIEVED
    assert osm.url == "https://download.geofabrik.de/x-latest.osm.pbf"
    assert osm.sha256 == "ab" * 32


def test_population_names_the_product_and_the_epoch_that_was_read() -> None:
    [ghsl] = _vintages(
        _entry(
            "raster_grid",
            {"": _source("https://jrc.example/tile.zip")},
            details={
                "population_source": {
                    "certified": True,
                    "dataset_id": "ghsl_ghs_pop_r2023a",
                    "fetch": {"year": 2025, "release": "R2023A", "projection": True},
                }
            },
        )
    )
    assert "GHS-POP" in ghsl.title
    assert (ghsl.describes, ghsl.projection, ghsl.release) == ("2025", True, "R2023A")

    [census] = _vintages(_entry("raster_grid", {"": _source()}))
    assert (census.title, census.describes, census.url) == ("City census", None, None)


def test_each_timetable_has_its_own_line_and_its_address_is_left_out() -> None:
    fetched, uploaded = _vintages(
        _entry(
            "gtfs",
            {
                "upload:0": _source("upload:0"),
                "mdb-9": _source("https://trains.example/gtfs?key=secret"),
            },
            parameters={"date_range": ["20260405", "20260605"]},
        )
    )
    assert (uploaded.title, uploaded.release) == ("City buses", None)
    assert (fetched.title, fetched.release) == ("Regional trains", "mdb-9")
    assert uploaded.describes == fetched.describes == "2026-04-05/2026-06-05"
    assert fetched.url is None


def test_a_satellite_layer_lists_each_scene_once_and_the_days_it_covers() -> None:
    year, landsat = _vintages(
        _entry(
            "landsat_hot_season",
            {
                "": _source(
                    metadata={
                        "season": {"start": "2026-05-01", "end": "2026-09-01"},
                        "scene_ids": {"lst": ["b", "a"], "toa": ["a"]},
                    }
                )
            },
        ),
        _entry(
            "ndvi_year",
            {"": _source(metadata={"scene_ids": ["s2"]})},
            details={"year": 2025},
        ),
    )
    # The recorded end is the first day left out.
    assert landsat.describes == "2026-05-01/2026-08-31"
    assert landsat.scene_ids == ["a", "b"]
    assert (year.describes, year.scene_ids) == ("2025", ["s2"])


def test_the_season_is_ranked_on_the_five_years_before_it() -> None:
    [modis] = _vintages(
        _entry(
            "heat_season",
            {
                "": _source(
                    metadata={"window": ["2026-05-01", "2026-09-01"], "year": 2026}
                )
            },
        )
    )
    assert modis.describes == "2021/2025"


def test_urban_heat_is_listed_by_the_datasets_it_read() -> None:
    found = {
        vintage.title: vintage
        for vintage in _vintages(
            _entry(
                "urban_heat",
                {
                    "age_structure/ESP": _source(
                        metadata={"release": "R2025A", "year": 2026, "published": True}
                    ),
                    "age_structure/VAT": _source(
                        metadata={"release": "R2025A", "year": 2026, "published": False}
                    ),
                    "lcz": _source(metadata={"version": "v3"}),
                    "grdi": _source("/srv/grdi", metadata={"missing_files": ["x"]}),
                    "water": _source(metadata={"downloaded_on": "2026-11-02"}),
                },
                details={"method": "legacy_open"},
            )
        )
    }
    assert set(found) == {
        "WorldPop age structure (ESP)",
        "Global map of local climate zones",
        "OpenStreetMap water polygons",
    }  # what does not exist was not read
    # Each by its own licence, not by all those of urban heat.
    assert {v.licence for v in found.values()} == {"CC-BY-4.0", "ODbL-1.0"}
    ages = found["WorldPop age structure (ESP)"]
    assert (ages.describes, ages.release) == ("2026", "R2025A")
    water = found["OpenStreetMap water polygons"]
    assert water.retrieved_at == datetime(2026, 11, 2, tzinfo=UTC)


def test_earth_engine_copies_are_dated_by_their_images_and_updates() -> None:
    ages, assets = _vintages(
        _entry(
            "urban_heat",
            {
                "age_structure": _source(metadata={"ids": ["ESP_2020", "RUS_W_2020"]}),
                "heat_assets": _source(
                    metadata={
                        "versions": {
                            "shdi": "2025-03-12T22:27:55.691039Z",
                            "coastlines": "2025-05-03T01:54:14.653650Z",
                        }
                    }
                ),
            },
        )
    )
    assert ages.describes == "2020"
    assert assets.release == "2025-05-03"


def test_what_was_worked_out_from_other_inputs_is_not_an_input() -> None:
    assert _vintages(*(_entry(r, {}) for r in ("network", "poi", "greenness"))) == []


def test_the_study_area_is_dated_by_its_run_and_comes_first() -> None:
    file = {"name": "city.geojson", "sha256": "cd" * 32}
    region, osm = _vintages(
        _entry("osm", {"": _source("/srv/own.pbf")}),
        _entry("region", {}, files=[file]),
    )
    assert (region.role, region.sha256) == ("region", "cd" * 32)
    assert region.retrieved_at == datetime(2026, 12, 20, 9, tzinfo=UTC)
    assert osm.url is None  # a path of the server's


def test_a_layer_kept_from_an_unrecorded_run_is_listed_without_dates() -> None:
    [heat] = _vintages(_entry("urban_heat", None))
    assert (heat.title, heat.retrieved_at, heat.describes) == ("urban_heat", None, None)
