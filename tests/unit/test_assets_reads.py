"""The satellite datasets a project read, as the Data page lists them.

A scene is read by window from its provider, so no file is kept and the file inventory
says nothing of it. Each layer loader's one feature says what was read.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api.routes.assets import AssetRead, asset_reads
from ghsci.orchestration.resolver.apply_provisioning import (
    HEAT_DATASETS,
    LAYER_DATASETS,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


class _Backend:
    """The repositories the reads are built from."""

    def __init__(self, layers: dict[str, dict[str, Any] | None]) -> None:
        self._features: dict[str, list[Any]] = {}
        runs = []
        for slug, attributes in layers.items():
            if attributes is None:
                continue
            run = SimpleNamespace(
                id=uuid4(),
                status="succeeded",
                started_at=NOW,
                completed_at=NOW,
                error=None,
                code_version="abc",
            )
            runs.append(run)
            self._features[slug] = [
                SimpleNamespace(
                    type_slug=slug,
                    source_id=uuid4(),
                    ingestion_run_id=run.id,
                    attributes_json=attributes,
                )
            ]
        self.feature = SimpleNamespace(
            list_current_features=lambda *, feature_type_slug: self._features.get(
                feature_type_slug, []
            )
        )
        self.ingestion_run = SimpleNamespace(
            list_by_ids=lambda ids: [r for r in runs if r.id in ids]
        )
        # no urban heat step yet
        self.source_catalog = SimpleNamespace(list=lambda: [])


def _built(period: list[str], found: int, used: int) -> dict[str, Any]:
    return {
        "period": period,
        "scenes_found": found,
        "scenes_with_clear_pixels": used,
        "scene_ids": [f"s{i}" for i in range(found)],
        "path": "/somewhere/layer.tif",
    }


YEAR = _built(["2025-01-01", "2026-01-01"], 279, 270)
HOT = ["2025-05-01", "2025-09-01"]


def _by_layer(reads: list[AssetRead]) -> dict[str, AssetRead]:
    return {read.layer: read for read in reads}


def test_each_layer_with_a_feature_is_one_read_of_its_dataset() -> None:
    reads = _by_layer(
        asset_reads(
            _Backend(
                {
                    "ndvi_year": YEAR,
                    "landsat_hot_season": _built(HOT, 54, 50),
                    "s2_hot_season": _built(HOT, 120, 118),
                }
            )
        )
    )
    assert sorted(reads) == ["landsat_hot_season", "ndvi_year", "s2_hot_season"]
    year = reads["ndvi_year"]
    assert year.dataset == "Sentinel-2 L2A" == reads["s2_hot_season"].dataset
    assert year.attribution == "Contains modified Copernicus Sentinel data"
    assert year.license == "Copernicus Sentinel data terms"
    # the publisher, not the loader's "derived"
    assert year.provider == LAYER_DATASETS["ndvi_year"].provider != "derived"
    assert str(year.source_url) == LAYER_DATASETS["ndvi_year"].url
    # the layer stores the day after the last one; the page shows the last
    assert (year.period_from, year.period_to) == (date(2025, 1, 1), date(2025, 12, 31))
    assert year.scenes_found == 279
    assert year.ingest is not None and year.ingest.status == "succeeded"
    landsat = reads["landsat_hot_season"]
    assert landsat.dataset == LAYER_DATASETS["landsat_hot_season"].title
    assert landsat.scenes_found == 54


def test_a_layer_never_built_is_no_read() -> None:
    reads = asset_reads(_Backend({"ndvi_year": YEAR, "s2_hot_season": None}))
    assert [read.layer for read in reads] == ["ndvi_year"]
    assert asset_reads(_Backend({})) == []


def test_a_layer_that_found_no_scene_is_a_read_of_nothing() -> None:
    """It says why the index has no value."""
    nothing = {
        "period": HOT,
        "scenes_found": 0,
        "scenes_with_clear_pixels": 0,
        "scene_ids": [],
        "path": None,
        "reason": "no_scenes",
    }
    (read,) = asset_reads(_Backend({"landsat_hot_season": nothing}))
    assert read.scenes_found == 0
    assert (read.period_from, read.period_to) == (date(2025, 5, 1), date(2025, 8, 31))


def test_every_layer_role_names_its_dataset() -> None:
    from ghsci.loaders.builtins._layer_roles import (
        LANDSAT_HOT_SEASON,
        NDVI_YEAR,
        S2_HOT_SEASON,
    )

    assert set(LAYER_DATASETS) == {NDVI_YEAR, LANDSAT_HOT_SEASON, S2_HOT_SEASON}
    for dataset in LAYER_DATASETS.values():
        assert dataset.url.startswith("https://")


# ---- the other data urban heat reads -------------------------------------------


class _HeatBackend(_Backend):
    """With the urban heat source and the runs it has had."""

    def __init__(
        self, layers: dict[str, dict[str, Any] | None], heat_runs: list[Any]
    ) -> None:
        super().__init__(layers)
        heat = SimpleNamespace(id=uuid4(), slot_name="urban_heat")
        self.source_catalog = SimpleNamespace(list=lambda: [heat])
        self.ingestion_run.list_by_source = (  # type: ignore[attr-defined]
            lambda source_id, *, status=None: [
                run
                for run in heat_runs
                if source_id == heat.id and status in (None, run.status)
            ]
        )


def _heat_run(
    details: dict[str, Any], *, minutes: int = 0, status: str = "succeeded"
) -> Any:
    at = datetime(2026, 12, 7, 12, minutes, tzinfo=UTC)
    return SimpleNamespace(
        id=uuid4(),
        status=status,
        started_at=at,
        completed_at=at,
        error=None,
        code_version="abc",
        details_json=details,
    )


#: What a legacy run's details say it read (``_urban_heat_legacy.legacy_run``,
#: ``heat_inputs.open_inputs`` / ``ee_inputs``).
OPEN = {
    "method": "legacy_open",
    "inputs": {
        "lcz": "zenodo",
        "ages": "worldpop_r2025a",
        "grdi": True,
        "land_share": "osm_water_polygons",
    },
    "worldpop": {"release": "R2025A", "year": 2025, "countries": ["CZE"]},
    "grdi": {"version": "v1", "missing_files": []},
}
EE = {
    "method": "legacy_ee",
    "inputs": {
        "lcz": "earth_engine",
        "ages": "worldpop_gp_100m",
        "grdi": True,
        "land_share": "guhvi_coastlines",
    },
}
SEASON = {"window": HOT, "year": 2025, "scale_m": 100.0, "metric_crs": "EPSG:32628"}


def _datasets(reads: list[AssetRead]) -> dict[str, AssetRead]:
    return {read.dataset: read for read in reads if read.layer == "urban_heat"}


@pytest.mark.parametrize("details", [OPEN, EE])
def test_heat_inputs_are_listed_under_each_method(details: dict[str, Any]) -> None:
    from ghsci.loaders.pins import URBAN_HEAT_DATASETS

    reads = _datasets(asset_reads(_HeatBackend({}, [_heat_run(details)])))
    parts = (
        ("lcz", "age_structure", "grdi", "water")
        if details is OPEN
        else ("lcz", "age_structure", "heat_assets")
    )
    # named as the pins name them
    assert sorted(reads) == sorted(URBAN_HEAT_DATASETS[part] for part in parts)
    for read in reads.values():
        assert read.scenes_found is None and read.period_from is None
        assert read.ingest is not None and read.ingest.status == "succeeded"
    on_ee = {read.provider for read in reads.values()} - {""}
    assert all(("Earth Engine" in p) == (details is EE) for p in on_ee)


def test_open_heat_says_the_release_it_read() -> None:
    reads = _datasets(asset_reads(_HeatBackend({}, [_heat_run(OPEN)])))
    assert reads["Global map of local climate zones"].release == "v3.0.0"
    assert reads["WorldPop age structure"].release == "R2025A, year 2025"
    assert reads["Global Gridded Relative Deprivation Index (GRDI)"].release == "v1"


def test_a_dataset_the_run_could_not_read_is_not_listed() -> None:
    """No country WorldPop publishes, no copy of GRDI on the server."""
    inputs = OPEN["inputs"] | {"ages": None, "grdi": False}
    reads = _datasets(
        asset_reads(_HeatBackend({}, [_heat_run(OPEN | {"inputs": inputs})]))
    )
    assert sorted(reads) == [
        "Global map of local climate zones",
        "OpenStreetMap water polygons",
    ]
    assert asset_reads(_HeatBackend({}, [])) == []


def test_a_run_that_did_not_succeed_says_nothing_of_what_was_read() -> None:
    good = _heat_run(OPEN, minutes=1)
    failed = _heat_run(EE, minutes=9, status="failed")
    reads = _datasets(asset_reads(_HeatBackend({}, [good, failed])))
    assert "OpenStreetMap water polygons" in reads


def test_the_run_that_settled_last_is_the_one_read_from() -> None:
    old = _heat_run(OPEN, minutes=1)
    new = _heat_run(EE, minutes=9)
    for runs in ([old, new], [new, old]):
        reads = _datasets(asset_reads(_HeatBackend({}, runs)))
        assert "OpenStreetMap water polygons" not in reads


@pytest.mark.parametrize("method", ["legacy_ee", "legacy_open"])
def test_heat_layers_are_credited_per_sensor_and_method(method: str) -> None:
    from ghsci.orchestration.resolver.apply_provisioning import (
        EARTH_ENGINE_LANDSAT,
        EARTH_ENGINE_SENTINEL2,
    )

    layers = {
        slug: _built(HOT, 3, 3) | {"method": method}
        for slug in ("landsat_hot_season", "s2_hot_season")
    }
    reads = _by_layer(asset_reads(_Backend(layers)))
    landsat, s2 = reads["landsat_hot_season"], reads["s2_hot_season"]
    if method == "legacy_ee":
        assert landsat.dataset == EARTH_ENGINE_LANDSAT.title
        assert s2.dataset == EARTH_ENGINE_SENTINEL2.title
    else:
        assert landsat.dataset == LAYER_DATASETS["landsat_hot_season"].title
        assert s2.dataset == LAYER_DATASETS["s2_hot_season"].title
        assert "Earth Engine" not in landsat.provider + s2.provider


@pytest.mark.parametrize("method", ["legacy_ee", "legacy_open"])
def test_the_season_is_a_read_of_modis_over_the_five_years_before(
    method: str,
) -> None:
    (read,) = asset_reads(_Backend({"heat_season": SEASON | {"method": method}}))
    assert read.layer == "heat_season" and "MOD11A1" in read.dataset
    assert (read.period_from, read.period_to) == (date(2020, 1, 1), date(2024, 12, 31))
    assert ("Earth Engine" in read.provider) == (method == "legacy_ee")


def test_every_heat_dataset_says_where_it_comes_from() -> None:
    for dataset in HEAT_DATASETS.values():
        assert dataset.url.startswith("https://")
        assert dataset.provider and dataset.attribution and dataset.licence


@pytest.mark.parametrize("method", ["legacy_ee", "legacy_ee_scl"])
def test_a_layer_earth_engine_built_names_earth_engine(method: str) -> None:
    (read,) = asset_reads(_Backend({"ndvi_year": YEAR | {"method": method}}))
    assert read.dataset == "Sentinel-2 L2A (harmonized)"
    assert read.provider == "ESA Copernicus, through Google Earth Engine"
    assert str(read.source_url) == (
        "https://developers.google.com/earth-engine/datasets/catalog/"
        "COPERNICUS_S2_SR_HARMONIZED"
    )
    assert read.attribution == "Contains modified Copernicus Sentinel data"


def test_a_layer_built_from_open_data_names_earth_search() -> None:
    (read,) = asset_reads(_Backend({"ndvi_year": YEAR | {"method": "reviewed"}}))
    assert read.provider == LAYER_DATASETS["ndvi_year"].provider
    assert "Earth Search" in read.provider
