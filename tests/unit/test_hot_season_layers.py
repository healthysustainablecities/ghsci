"""The two hot-season layer loaders on synthetic Landsat and Sentinel-2 scenes."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
import shapely.wkb

from ghsci.imagery import chelsa
from ghsci.loaders.builtins import hot_season
from ghsci.loaders.types import CuratedWriteBatch, ResolvedSource
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

FIXED: dict[str, Any] = {"season": "fixed", "season_start_month": 6}
COLLECTION = {
    "landsat_hot_season": "landsat-c2-l2",
    "s2_hot_season": "sentinel-2-c1-l2a",
}
BANDS = {
    "landsat_hot_season": ["lst_c", "albedo", "lst_c_count", "albedo_count"],
    "s2_hot_season": ["ndvi", "ndbi", "ndvi_count", "ndbi_count"],
}
ROLES = list(COLLECTION)


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return s2.heat_setup(tmp_path, monkeypatch)


def _derive(
    setup: dict[str, Any], tmp_path: Path, role: str, **params: Any
) -> CuratedWriteBatch:
    context = s2.hot_season_context(tmp_path, role, **FIXED | params)
    return s2.hot_season_loaders()[role]().derive(
        context, {"region": setup["upstreams"]["region"]}
    )


def _attrs(batch: CuratedWriteBatch) -> dict[str, Any]:
    (feature,) = batch.features
    return feature.attributes_json


@pytest.mark.parametrize("role", ROLES)
def test_a_layer_is_one_feature_that_points_to_its_composite(
    tmp_path: Path, setup: dict[str, Any], role: str
) -> None:
    batch = _derive(setup, tmp_path, role)
    (feature,) = batch.features
    attrs = feature.attributes_json
    assert feature.type_slug == feature.source_record_ref == role
    # the acquisition region, as the network's feature is the region
    assert shapely.wkb.loads(bytes.fromhex(feature.geometry_wkb_hex)).equals(
        s2.utm_box(0, 400)
    )
    assert attrs["bands"] == BANDS[role]
    assert attrs["period"] == ["2025-06-01", "2025-10-01"]
    assert attrs["season"] == {
        "rule": "fixed",
        "start_month": 6,
        "monthly_tasmax": None,
    }
    # the search sorts them
    assert attrs["scene_ids"] == sorted(
        str(i["id"]) for i in setup["scenes"][COLLECTION[role]]
    )
    assert attrs["scenes_found"] == len(attrs["scene_ids"])
    assert attrs["scenes_with_clear_pixels"] >= 1
    with rasterio.open(attrs["path"]) as src:
        # two means, then how many clear readings each had
        assert src.count == 4
        assert attrs["size_bytes"] == Path(attrs["path"]).stat().st_size
        assert attrs["grid"]["width"] == src.width
        assert np.isfinite(src.read(1)).any() and src.read(3).max() >= 1
    assert json.loads(json.dumps(attrs)) == attrs
    assert batch.details_json["outcome"] == "ok"
    assert batch.details_json["composite_cache"] == "built"
    (artifact,) = batch.required_artifacts
    assert sorted(m.member_name for m in artifact.members) == sorted(
        [Path(attrs["path"]).name, "meta.json"]
    )


@pytest.mark.parametrize("role", ROLES)
def test_a_found_composite_gives_the_same_feature(
    tmp_path: Path, setup: dict[str, Any], role: str
) -> None:
    context = s2.hot_season_context(tmp_path, role, **FIXED)
    upstreams = {"region": setup["upstreams"]["region"]}
    loader = s2.hot_season_loaders()[role]()
    built, found = loader.derive(context, upstreams), loader.derive(context, upstreams)
    assert built.details_json["composite_cache"] == "built"
    assert found.details_json["composite_cache"] == "hit"
    assert found.features == built.features


def _moved(setup: dict[str, Any], role: str, period: list[str]) -> ResolvedSource:
    """The source of a run whose window moved and found the same scenes."""
    return ResolvedSource(
        source_key=role,
        provider="stac",
        source_uri="",
        identity_sha256="0" * 64,
        resolved_at=datetime.now(UTC),
        metadata={
            "hot_season": period,
            "start_month": 7,
            "monthly_tasmax": None,
            # in the order the search gives them
            "items": sorted(
                setup["scenes"][COLLECTION[role]], key=lambda item: str(item["id"])
            ),
        },
    )


@pytest.mark.parametrize("role", ROLES)
def test_a_window_that_moves_with_the_same_scenes_builds_nothing(
    tmp_path: Path, setup: dict[str, Any], role: str
) -> None:
    context = s2.hot_season_context(tmp_path, role, **FIXED)
    upstreams = {"region": setup["upstreams"]["region"]}
    loader = s2.hot_season_loaders()[role]()
    first = loader.derive(context, upstreams)
    period = ["2025-07-01", "2025-11-01"]
    later = loader.derive(
        context.model_copy(update={"resolved_source": _moved(setup, role, period)}),
        upstreams,
    )
    assert later.details_json["composite_cache"] == "hit"
    assert _attrs(later)["path"] == _attrs(first)["path"]
    # the file is the same; the season it stands for is this run's
    assert _attrs(later)["period"] == period
    assert _attrs(later)["season"]["start_month"] == 7


@pytest.mark.parametrize("role", ROLES)
def test_no_scene_still_gives_one_feature(
    tmp_path: Path, setup: dict[str, Any], role: str
) -> None:
    setup["scenes"][COLLECTION[role]] = []
    batch = _derive(setup, tmp_path, role)
    attrs = _attrs(batch)
    assert attrs["path"] is None and attrs["layer_key"] is None
    assert attrs["reason"] == "no_scenes"
    assert attrs["bands"] == BANDS[role] and attrs["scene_ids"] == []
    assert attrs["scenes_with_clear_pixels"] == 0
    assert attrs["period"] == ["2025-06-01", "2025-10-01"]
    assert batch.required_artifacts == []
    assert batch.details_json["outcome"] == "no_scenes"


def _source(setup: dict[str, Any], role: str, **params: Any) -> ResolvedSource:
    loader = s2.hot_season_loaders()[role]
    resolved = loader.resolve_runtime_params(
        {"feature_type_id": str(s2.HOT_SEASON_TYPE_IDS[role]), "year": 2025} | params,
        {"region": setup["upstreams"]["region"]},
    )
    return loader.resolve_source_with_context(
        resolved,
        cache_catalog_path=None,
        cache_enabled=False,
        source_update_mode="use_available",
    )


@pytest.mark.parametrize("role", ROLES)
def test_the_source_is_the_season_and_the_loaders_own_scenes(
    setup: dict[str, Any], role: str
) -> None:
    found = _source(setup, role, **FIXED)
    assert found.metadata["hot_season"] == ["2025-06-01", "2025-10-01"]
    assert found.metadata["start_month"] == 6
    assert _source(setup, role, **FIXED).identity_sha256 == found.identity_sha256
    # another window, the same scenes
    moved = _source(setup, role, season="fixed", season_start_month=7)
    assert moved.identity_sha256 != found.identity_sha256
    # the other sensor's scenes are not this loader's
    (other,) = set(ROLES) - {role}
    setup["scenes"][COLLECTION[other]] = []
    assert _source(setup, role, **FIXED).identity_sha256 == found.identity_sha256
    setup["scenes"][COLLECTION[role]] = []
    assert _source(setup, role, **FIXED).identity_sha256 != found.identity_sha256


@pytest.mark.parametrize("role", ROLES)
def test_the_source_needs_the_runtime_parameters(role: str) -> None:
    with pytest.raises(ValueError, match="resolve_runtime_params must run first"):
        s2.hot_season_loaders()[role].resolve_source_with_context(
            {"feature_type_id": str(s2.HOT_SEASON_TYPE_IDS[role]), "year": 2025},
            cache_catalog_path=None,
            cache_enabled=False,
            source_update_mode="use_available",
        )


@pytest.mark.parametrize("role", ROLES)
def test_the_season_comes_from_the_climate_of_the_region(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    monkeypatch.setattr(chelsa, "URL", s2.chelsa_months(tmp_path, hottest_first=7))
    attrs = _attrs(_derive(setup, tmp_path, role, season="chelsa_tasmax"))
    assert attrs["period"] == ["2025-07-01", "2025-11-01"]
    assert attrs["season"]["rule"] == "chelsa_tasmax"
    assert attrs["season"]["start_month"] == 7
    assert len(attrs["season"]["monthly_tasmax"]) == 12
    assert json.loads(json.dumps(attrs)) == attrs


def test_the_two_loaders_read_the_climate_once_between_them(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Any] = []
    monkeypatch.setattr(
        chelsa, "monthly_tasmax", lambda region: asked.append(region) or [20.0] * 12
    )
    store = {
        "fetch_cache_dir": str(tmp_path / "climate"),
        "fetch_cache_catalog_path": str(tmp_path / "catalog.sqlite"),
    }
    for role in ROLES:
        assert _source(setup, role, **store).metadata["monthly_tasmax"] == [20.0] * 12
    assert len(asked) == 1
    # over the region itself, not the area the composite covers
    assert asked[0].equals(s2.utm_box(0, 400))


@pytest.mark.parametrize("role", ROLES)
def test_a_fixed_season_reads_no_climate(
    setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    def unreachable(region: Any) -> list[float]:
        raise AssertionError("the climate was read")

    monkeypatch.setattr(chelsa, "monthly_tasmax", unreachable)
    assert _source(setup, role, **FIXED).metadata["monthly_tasmax"] is None


@pytest.mark.parametrize("role", ROLES)
def test_a_month_without_a_temperature_stops_the_loader(
    setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    monkeypatch.setattr(
        chelsa, "monthly_tasmax", lambda region: [float("nan")] + [20.0] * 11
    )
    with pytest.raises(ValueError, match="month 1"):
        _source(setup, role)


@pytest.mark.parametrize("role", ROLES)
def test_a_later_year_takes_the_last_season_that_has_ended(
    tmp_path: Path, setup: dict[str, Any], role: str
) -> None:
    today = date.today()
    attrs = _attrs(_derive(setup, tmp_path, role, year=today.year + 1))
    assert date.fromisoformat(attrs["period"][1]) <= today


def test_the_composites_keep_the_keys_they_had_inside_heat(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """The folders the value pins name: a key that moved would build every city's
    composites under a new name for nothing."""
    pins = json.loads(
        (
            Path(__file__).resolve().parents[1] / "fixtures/imagery/value_pins.json"
        ).read_text()
    )["heat"]["artifacts"]
    seen = sorted(
        f"{Path(_attrs(batch)['path']).name}:{_attrs(batch)['layer_key'][:16]}"
        for batch in s2.run_hot_season(tmp_path, setup["upstreams"], **FIXED).values()
    )
    assert seen == pins


def test_the_loaders_are_optional_and_read_only_the_region() -> None:
    for role, loader in s2.hot_season_loaders().items():
        spec = loader.__loader_spec__
        assert spec.integration_role == role
        assert spec.required is False
        assert spec.upstream_loaders == ["region"]
        assert spec.produces_feature_types == [role]
    assert hot_season.RECIPE_VERSION == "3"
