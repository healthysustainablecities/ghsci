"""The gate harness runs legacy's layers through the app's own runner, on a project it
keeps: the network is stubbed, the project, runner and stores are real."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from ghsci.imagery import landsat, legacy_heat, sentinel2
from ghsci.loaders.builtins.heat_season import HeatSeasonLoader
from ghsci.settings.deployment import UsgsSettings
from ghsci.testing import legacy_runs

pytestmark = pytest.mark.integration

#: Monthly day maxima whose hottest four months are May to August, Las Palmas' season.
MONTHLY = [20.0, 21.0, 22.0, 24.0, 30.0, 31.0, 33.0, 32.0, 26.0, 24.0, 22.0, 21.0]


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Every network hook of the three heat loaders, counted."""
    calls = {"monthly": 0, "landsat": 0, "sentinel2": 0, "read": 0}

    def monthly(cls: Any, p: Any) -> list[float]:
        calls["monthly"] += 1
        return MONTHLY

    def found(sensor: str, item: dict[str, Any]) -> Any:
        def search(*args: Any) -> list[dict[str, Any]]:
            calls[sensor] += 1
            return [item]

        return search

    def season(keys: tuple[str, ...]) -> Any:
        def read(items: Any, grids: Any, **kwargs: Any) -> Any:
            calls["read"] += 1
            layers = {
                k: {
                    n: (np.full(g.x.shape, 1.5), np.ones(g.x.shape))
                    for n, g in grids.items()
                }
                for k in keys
            }
            return layers, {}

        return read

    scene = {"id": "LC08_A", "properties": {"platform": "landsat-8"}}
    tile = {"id": "S2B_A", "properties": {}}
    monkeypatch.setattr(HeatSeasonLoader, "_monthly", classmethod(monthly))
    monkeypatch.setattr(UsgsSettings, "credentials", lambda self: None)
    monkeypatch.setattr(landsat, "search", found("landsat", scene))
    monkeypatch.setattr(landsat, "items_by_id", lambda ids: [scene])
    monkeypatch.setattr(landsat, "listed_by_usgs", lambda *a: [])
    monkeypatch.setattr(landsat, "missing_from_planetary", lambda *a, **k: [])
    monkeypatch.setattr(sentinel2, "search", found("sentinel2", tile))
    monkeypatch.setattr(sentinel2, "items_by_id", lambda *a: [tile])
    monkeypatch.setattr(legacy_heat, "landsat_season", season(("lst", "albedo")))
    monkeypatch.setattr(legacy_heat, "sentinel2_season", season(("ndvi", "ndbi")))
    return calls


def test_run_layers_runs_the_chain_through_the_runner(
    tmp_path: Path, network: dict[str, int]
) -> None:
    run = legacy_runs.run_layers("lp", "legacy_open", tmp_path)
    assert list(run.results) == [
        "region",
        "heat_season",
        "landsat_hot_season",
        "s2_hot_season",
    ]
    assert legacy_runs.window(run) == ("2025-05-01", "2025-09-01")
    assert run.results["s2_hot_season"].params["method"] == "legacy_open"
    assert run.results["landsat_hot_season"].params["metric_crs"] == "EPSG:5635"
    assert not any(run.reused.values())
    assert network == {"monthly": 1, "landsat": 1, "sentinel2": 1, "read": 2}


def test_second_run_reuses_everything(tmp_path: Path, network: dict[str, int]) -> None:
    legacy_runs.run_layers("lp", "legacy_open", tmp_path)
    before = dict(network)
    again = legacy_runs.run_layers("lp", "legacy_open", tmp_path)
    assert all(again.reused.values()), again.reused
    assert network == before
