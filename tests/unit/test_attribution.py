"""Tier 2 — the attribution and licence registry (``ghsci.catalog.attribution``):
what a project's figures credit, read from its ``catalog.data_source`` rows, the
population run they were computed from and the settings' timetables."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.catalog.attribution import (
    LICENCE_NOT_STATED,
    ODBL_NOTICE,
    doi_in,
    osm_replication_timestamp,
    project_credits,
    read_credits,
)
from ghsci.settings.metadata import (
    GTFS_GUAGUAS_2023_DATASET_METADATA,
    DatasetMetadata,
)
from ghsci.storage.ids import DataSourceId, IngestionRunId, RunId
from ghsci.storage.interfaces.source_catalog import DataSourceRow

pytestmark = pytest.mark.unit

_GHS_POP_DOI = "10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE"


def _row(role: str, **citation: Any) -> DataSourceRow:
    fields: dict[str, Any] = {
        "title": "Unspecified source",
        "attribution": "No attribution recorded",
        "license": "Unknown",
    } | citation
    return DataSourceRow(
        id=DataSourceId(uuid4()),
        slot_name=role,
        provider="test",
        storage_type="vector",
        integration_role=role,  # type: ignore[arg-type]
        loader=role,
        created_at=datetime(2026, 10, 1, tzinfo=UTC),
        **fields,
    )


def _certified(dataset_id: str) -> dict[str, Any]:
    return {"population_source": {"dataset_id": dataset_id, "certified": True}}


def _feed(title: str, licence: str) -> DatasetMetadata:
    return DatasetMetadata(
        title=title,
        attribution=title,
        license=licence,
        citations=[f"https://mobilitydatabase.org/feeds/gtfs/{title}"],
    )


def test_openstreetmap_is_credited_with_the_odbl_notice() -> None:
    (osm,) = project_credits([_row("osm", attribution="whatever", license="ODbL")])
    assert osm.attribution == "© OpenStreetMap contributors"
    assert (osm.licence, osm.licence_stated) == ("ODbL-1.0", True)
    assert osm.licence_url == "https://opendatacommons.org/licenses/odbl/1-0/"
    assert osm.notice == ODBL_NOTICE
    assert osm.url == "https://www.openstreetmap.org/copyright"


@pytest.mark.parametrize(
    ("dataset_id", "doi", "attribution"),
    [
        ("ghsl_ghs_pop_r2023a", _GHS_POP_DOI, "© European Commission JRC"),
        (
            "worldpop_r2025a",
            "10.5258/SOTON/WP00839",
            "© WorldPop, University of Southampton",
        ),
    ],
)
def test_population_is_the_dataset_its_run_was_certified_as(
    dataset_id: str, doi: str, attribution: str
) -> None:
    """The slot row says nothing of the product: the run's certification does."""
    slot = _row("population", license="See ingestion-run allocation manifest")
    (population,) = project_credits([slot], population=_certified(dataset_id))
    assert (population.doi, population.attribution) == (doi, attribution)
    assert population.licence == "CC-BY-4.0"
    assert population.licence_url == "https://creativecommons.org/licenses/by/4.0/"


def test_a_raster_proven_to_be_no_product_is_credited_as_the_settings_state_it() -> (
    None
):
    slot = _row("population")
    uncertified = {
        "population_source": {"dataset_id": "ghs_pop_2023a", "certified": False}
    }
    assert project_credits([slot], population=uncertified) == []
    census = DatasetMetadata(
        title="Census 2021", attribution="© INE", license="", citations=["INE (2021)"]
    )
    (population,) = project_credits(
        [slot], population=uncertified, configured_population=census
    )
    assert (population.name, population.attribution) == ("Census 2021", "© INE")
    assert (population.licence, population.licence_stated) == (
        LICENCE_NOT_STATED,
        False,
    )


def test_each_timetable_carries_its_own_licence_or_says_none_is_stated() -> None:
    feeds = [
        _feed("ATM", "https://dati.comune.milano.it/licence"),
        _feed("Trenord", "Unknown"),
        GTFS_GUAGUAS_2023_DATASET_METADATA,
    ]
    credits = project_credits([_row("gtfs")], gtfs=feeds)
    assert [(c.name, c.licence, c.licence_stated) for c in credits] == [
        ("ATM", "https://dati.comune.milano.it/licence", True),
        ("Trenord", LICENCE_NOT_STATED, False),
        (
            GTFS_GUAGUAS_2023_DATASET_METADATA.title,
            "Public transit feed (see provider terms)",  # as the feed states it
            True,
        ),
    ]
    assert credits[0].licence_url == "https://dati.comune.milano.it/licence"
    assert credits[1].licence_url is None
    assert credits[0].url == "https://mobilitydatabase.org/feeds/gtfs/ATM"


def test_timetables_are_not_guessed_from_the_catalogs_single_row() -> None:
    """The catalog's one GTFS row names the first feed the project registered."""
    row = _row("gtfs", title="ATM", attribution="ATM", license="CC-BY-4.0")
    assert project_credits([row]) == []
    assert project_credits([row], gtfs=[]) == []


def test_the_projects_own_inputs_are_not_credited_and_a_credit_is_listed_once() -> None:
    benchmark = {
        "title": "Boeing et al. 2022 (25 cities)",
        "attribution": "Boeing G, Higgs C, Liu S, et al., Lancet Global Health",
        "license": "CC-BY-4.0",
        "citations_json": ["doi:10.1016/S2214-109X(22)00072-9"],
    }
    rows = [
        _row("region", title="Study region boundary"),
        _row("custom", title="Pedestrian network"),
        _row("reference_benchmark", **benchmark),
        _row("reference_benchmark", **benchmark),  # provisional, then exact
    ]
    (credit,) = project_credits(rows, gtfs=[_feed("ATM", "Unknown")])
    assert credit.role == "reference_benchmark"
    assert credit.doi == "10.1016/S2214-109X(22)00072-9"


def test_a_doi_is_read_from_a_citation() -> None:
    assert doi_in("Higgs C (2023). Zenodo. doi:10.5281/zenodo.1287763.") == (
        "10.5281/zenodo.1287763"
    )
    assert doi_in("https://www.openstreetmap.org") is None


def test_the_osm_replication_time_is_the_prepared_extracts() -> None:
    def manifest(prepared: Any) -> Any:
        return SimpleNamespace(
            standardized_asset_json={"metadata_json": {"prepared_osm": prepared}}
        )

    stamp = "2026-10-01T20:21:02Z"
    assert (
        osm_replication_timestamp(manifest({"source_replication_timestamp": stamp}))
        == stamp
    )
    assert (
        osm_replication_timestamp(manifest({"source_replication_timestamp": None}))
        is None
    )
    assert osm_replication_timestamp(None) is None  # a run prepared before it was kept


def test_the_generations_population_run_is_read() -> None:
    population, osm = _row("population"), _row("osm")
    generation = uuid4()

    def run(source: DataSourceRow, phase: Any, dataset_id: str) -> Any:
        return SimpleNamespace(
            id=IngestionRunId(uuid4()),
            source_id=source.id,
            status="succeeded",
            phase_run_id=phase,
            details_json=_certified(dataset_id),
        )

    current = run(population, generation, "worldpop_r2025a")
    newer = run(population, uuid4(), "ghsl_ghs_pop_r2023a")
    backend = SimpleNamespace(
        source_catalog=SimpleNamespace(list=lambda: [osm, population]),
        ingestion_run=SimpleNamespace(
            list_by_phase_run=lambda phase: (
                [current] if phase == RunId(generation) else []
            ),
            list_by_source=lambda source, status: [newer, current],
        ),
    )
    credits = read_credits(backend, data_generation=str(generation))
    assert [c.role for c in credits] == ["osm", "population"]
    assert credits[1].doi == "10.5258/SOTON/WP00839"
    # a generation whose phase names no run: the newest that succeeded
    other = read_credits(backend, data_generation=str(uuid4()))
    assert other[1].doi == _GHS_POP_DOI


def test_the_imagery_of_green_space_and_urban_heat_is_credited() -> None:
    row = _row(
        "custom",
        title="Sentinel-2 L2A annual NDVI",
        attribution="Contains modified Copernicus Sentinel data",
    ).model_copy(update={"slot_name": "greenness"})
    [credit] = project_credits([row])
    assert credit.role == "imagery"
    assert credit.attribution == "Contains modified Copernicus Sentinel data"


def test_a_layers_own_source_row_adds_no_credit() -> None:
    """The imagery is credited once, on the index that reads it: the layer loader's
    row names the same dataset and is not credited again."""
    green = _row(
        "custom",
        title="Sentinel-2 L2A annual NDVI",
        attribution="Contains modified Copernicus Sentinel data",
    ).model_copy(update={"slot_name": "greenness"})
    layer = _row(
        "custom",
        title="Sentinel-2 L2A",
        attribution="Contains modified Copernicus Sentinel data",
    ).model_copy(update={"slot_name": "ndvi_year"})
    assert project_credits([layer]) == []
    assert project_credits([green, layer]) == project_credits([green])


@pytest.mark.parametrize("slot", ["landsat_hot_season", "s2_hot_season"])
def test_a_hot_season_layers_source_row_adds_no_credit(slot: str) -> None:
    """Heat's row credits its imagery; the layers' own rows are not credited."""
    layer = _row(
        "custom",
        title="Landsat Collection 2 Level-2",
        attribution="Landsat 8-9 courtesy of the U.S. Geological Survey",
    ).model_copy(update={"slot_name": slot})
    assert project_credits([layer]) == []


def test_urban_heat_is_credited_by_the_method_its_run_used() -> None:
    """Settings say ``legacy_open`` but the generation's heat ran ``legacy_ee``: the
    credit is the run's, as the report's caption is."""
    from ghsci.catalog.imagery_datasets import heat_citation

    cited = {k: v for k, v in heat_citation("legacy_open").items() if k != "citations"}
    heat = _row("custom", **cited).model_copy(update={"slot_name": "urban_heat"})
    generation = uuid4()
    ran = SimpleNamespace(
        id=IngestionRunId(uuid4()),
        source_id=heat.id,
        status="succeeded",
        phase_run_id=generation,
        details_json={"method": "legacy_ee"},
    )
    backend = SimpleNamespace(
        source_catalog=SimpleNamespace(list=lambda: [heat]),
        ingestion_run=SimpleNamespace(
            list_by_phase_run=lambda phase: [ran],
            list_by_source=lambda source, status: [ran],
        ),
    )
    [credit] = read_credits(backend, data_generation=str(generation))
    assert credit.attribution == heat_citation("legacy_ee")["attribution"]
    assert credit.licence == heat_citation("legacy_ee")["license"]
    # no heat run yet: the row as registered
    backend.ingestion_run = SimpleNamespace(
        list_by_phase_run=lambda phase: [], list_by_source=lambda source, status: []
    )
    [credit] = read_credits(backend, data_generation=str(generation))
    assert credit.attribution == heat_citation("legacy_open")["attribution"]


def test_a_heat_method_this_release_does_not_know_keeps_the_registered_row() -> None:
    """A run recorded under a method since removed: the row as registered, no error."""
    from ghsci.catalog.attribution import generation_sources

    heat = _row("custom", attribution="as registered").model_copy(
        update={"slot_name": "urban_heat"}
    )
    ran = SimpleNamespace(
        source_id=heat.id, status="succeeded", details_json={"method": "reviewed"}
    )
    backend = SimpleNamespace(
        source_catalog=SimpleNamespace(list=lambda: (heat,)),
        ingestion_run=SimpleNamespace(
            list_by_phase_run=lambda phase: [ran],
            list_by_source=lambda source, status: [ran],
        ),
    )
    assert generation_sources(backend, str(uuid4())) == [heat]
