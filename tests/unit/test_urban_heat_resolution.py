"""How the resolver wires heat: the method to every heat loader, the season's year
and the metric CRS to ``heat_season`` only."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.hot_season import LandsatHotSeasonLoader, S2HotSeasonLoader
from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader
from ghsci.orchestration import resolve_apply_args
from ghsci.orchestration.resolver.apply_resolution import (
    _settings_only_args,
    loader_settings_identities,
    planned_loader_classes,
)
from ghsci.settings.urban_heat import UrbanHeatConfig
from ghsci.storage.ids import ProjectId
from ghsci.testing.factories import make_project_config
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.unit

_HEAT = ("heat_season", "landsat_hot_season", "s2_hot_season", "urban_heat")


def _args(tmp_path: Path, **overrides: Any) -> Any:
    with duckdb_backend(tmp_path) as db:
        pb = db.open_project_backend(ProjectId(uuid4()))
        return resolve_apply_args(
            make_project_config(**overrides), pb, cache_root=tmp_path / "cache"
        )


def test_heat_chain_runs_the_chosen_method(tmp_path: Path) -> None:
    args = _args(tmp_path, urban_heat=UrbanHeatConfig(method="legacy_open"))
    names = [c.__name__ for c in args.loader_classes]
    at = names.index("HeatSeasonLoader")
    assert names[at : at + 4] == [
        "HeatSeasonLoader",
        "LandsatHotSeasonLoader",
        "S2HotSeasonLoader",
        "UrbanHeatLoader",
    ]
    for role in _HEAT:
        assert args.params_by_role[role]["method"] == "legacy_open"
    assert "heat_season" in args.sources
    assert args.params_by_role["heat_season"]["fetch_cache_dir"] == str(
        tmp_path / "cache" / "modis"
    )


def test_default_method_is_earth_engine() -> None:
    assert UrbanHeatConfig().method == "legacy_ee"


def test_year_and_crs_go_to_the_season_only(tmp_path: Path) -> None:
    args = _args(tmp_path, metric_crs=None, target_year=2026)
    season = args.params_by_role["heat_season"]
    assert season["default_year"] == 2026
    assert "year" not in season
    for role in _HEAT:
        assert "metric_crs" not in args.params_by_role[role]
    for role in _HEAT[1:]:
        assert "year" not in args.params_by_role[role]


def test_a_set_year_and_crs_reach_the_season(tmp_path: Path) -> None:
    from ghsci.settings import CRSReference

    args = _args(
        tmp_path,
        metric_crs=CRSReference(id="EPSG:5635"),
        urban_heat=UrbanHeatConfig(year=2024),
    )
    p = args.params_by_role["heat_season"]
    assert p["year"] == 2024 and p["metric_crs"] == "EPSG:5635"
    assert "default_year" not in p


def test_settings_identities_know_heat_season() -> None:
    assert "heat_season" in loader_settings_identities(make_project_config())


def test_heat_season_is_an_upstream_of_every_heat_loader() -> None:
    for loader in (LandsatHotSeasonLoader, S2HotSeasonLoader, UrbanHeatLoader):
        spec = loader.__loader_spec__  # type: ignore[attr-defined]
        assert "heat_season" in spec.upstream_loaders
        assert spec.required is False


def test_a_stored_old_heat_setting_is_dropped_on_read() -> None:
    import json

    from pydantic import ValidationError

    from ghsci.settings import ProjectConfig
    from ghsci.settings.draft import project_config_from_stored_json

    stored = make_project_config().model_dump(mode="json", by_alias=True)
    stored["urban_heat"] = {"enabled": False, "scale_m": 500, "year": 2019}
    config = project_config_from_stored_json(json.dumps(stored))
    assert config.urban_heat == UrbanHeatConfig(year=2019)
    with pytest.raises(ValidationError, match="enabled"):
        ProjectConfig.model_validate(stored)


def test_the_season_reads_the_region_and_the_layers_its_buffer() -> None:
    config = make_project_config()
    config.region.buffer_m = 1600
    roles = [
        c.__loader_spec__.integration_role  # type: ignore[attr-defined]
        for c in planned_loader_classes(config)
    ]
    assert roles.index("urban_heat") > roles.index("raster_grid")
    identities = loader_settings_identities(config)
    for role in _HEAT:
        assert identities[role]["region_record_ref"] == "project_region"
        assert identities[role]["acquisition_region_record_ref"] != "project_region"


def test_the_download_store_is_not_a_setting() -> None:
    config = make_project_config()
    params = _settings_only_args(config).params_by_role
    assert params["heat_season"]["fetch_cache_dir"] == str(Path("<cache>") / "modis")
    assert params["urban_heat"]["fetch_cache_dir"] == "<cache>"
    identities = loader_settings_identities(config)
    for role in _HEAT:
        assert not {k for k in identities[role] if "cache" in k}
