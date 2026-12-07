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
    assert landsat.dataset == "Landsat Collection 2 Level-2"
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


FULL = {
    "lcz_version": "v3.0.0",
    "worldpop": {"release": "R2025A", "year": 2025, "countries": ["CZE"]},
    "grdi": {"version": "v1", "missing_files": []},
    "keys_written": ["lst_c", "lcz_rank", "popv_pct", "cdr", "shdi", "imr"],
}


def _datasets(reads: list[AssetRead]) -> dict[str, AssetRead]:
    return {read.dataset: read for read in reads if read.layer == "urban_heat"}


def test_urban_heat_lists_the_three_datasets_it_read() -> None:
    reads = _datasets(asset_reads(_HeatBackend({}, [_heat_run(FULL)])))
    assert sorted(reads) == sorted(
        HEAT_DATASETS[key].title for key in ("lcz", "worldpop_age", "grdi")
    )
    zones = reads[HEAT_DATASETS["lcz"].title]
    assert (zones.release, zones.license) == ("v3.0.0", "CC BY 4.0")
    assert zones.scenes_found is None and zones.period_from is None
    assert zones.ingest is not None and zones.ingest.status == "succeeded"
    # the year whose files were read, said as one
    assert reads[HEAT_DATASETS["worldpop_age"].title].release == "R2025A, year 2025"
    assert reads[HEAT_DATASETS["grdi"].title].release == "v1"


def test_a_dataset_is_listed_for_what_the_run_wrote_from_it() -> None:
    """Not for what it tried: with every GRDI file on the server and a city outside
    GRDI's extent, the run reads the files and writes nothing, and the page must
    not credit it. The same for a country file with no value over the city."""
    tried = FULL | {"keys_written": ["lst_c", "lcz_rank"]}
    reads = _datasets(asset_reads(_HeatBackend({}, [_heat_run(tried)])))
    assert list(reads) == [HEAT_DATASETS["lcz"].title]
    nothing = FULL | {"keys_written": ["lst_c"]}
    assert _datasets(asset_reads(_HeatBackend({}, [_heat_run(nothing)]))) == {}
    assert asset_reads(_HeatBackend({}, [])) == []


def test_a_run_that_did_not_succeed_says_nothing_of_what_was_read() -> None:
    good = _heat_run(FULL | {"lcz_version": "v2"}, minutes=1)
    failed = _heat_run(FULL, minutes=9, status="failed")
    reads = _datasets(asset_reads(_HeatBackend({}, [good, failed])))
    assert reads[HEAT_DATASETS["lcz"].title].release == "v2"


def test_the_run_that_settled_last_is_the_one_read_from() -> None:
    old = _heat_run(FULL | {"lcz_version": "v2"}, minutes=1)
    new = _heat_run(FULL, minutes=9)
    for runs in ([old, new], [new, old]):
        reads = _datasets(asset_reads(_HeatBackend({}, runs)))
        assert reads[HEAT_DATASETS["lcz"].title].release == "v3.0.0"


def test_the_climate_is_a_read_of_each_layer_that_found_its_season_in_it() -> None:
    climate = {"rule": "chelsa_tasmax", "start_month": 5, "monthly_tasmax": [1.0] * 12}
    fixed = {"rule": "fixed", "start_month": 6, "monthly_tasmax": None}
    backend = _HeatBackend(
        {
            "landsat_hot_season": _built(HOT, 54, 50) | {"season": climate},
            "s2_hot_season": _built(HOT, 120, 118) | {"season": climate},
            "ndvi_year": YEAR,
        },
        [],
    )
    title = HEAT_DATASETS["chelsa"].title
    reads = [read for read in asset_reads(backend) if read.dataset == title]
    assert sorted(read.layer for read in reads) == [
        "landsat_hot_season",
        "s2_hot_season",
    ]
    assert {read.license for read in reads} == {"CC0"}
    assert all(read.scenes_found is None for read in reads)
    # months set by hand read no climate
    by_hand = _HeatBackend(
        {"landsat_hot_season": _built(HOT, 54, 50) | {"season": fixed}}, []
    )
    assert all(read.dataset != title for read in asset_reads(by_hand))


def test_every_heat_dataset_says_where_it_comes_from() -> None:
    assert set(HEAT_DATASETS) == {"chelsa", "lcz", "worldpop_age", "grdi"}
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
