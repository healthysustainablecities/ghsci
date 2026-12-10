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
            "season": {"start": period[0], "end": period[1]},
            # in the order the search gives them
            "scene_ids": sorted(
                str(i["id"]) for i in setup["scenes"][COLLECTION[role]]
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
        context.model_copy(
            update={"resolved_sources": {"": _moved(setup, role, period)}}
        ),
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
    return s2.hot_season_loaders()[role].resolve_source_with_context(
        _runtime(setup, role, **params),
        cache_catalog_path=None,
        cache_enabled=False,
        source_update_mode="use_available",
        pinned={},
    )[""]


def _runtime(setup: dict[str, Any], role: str, **params: Any) -> dict[str, Any]:
    """The loader's parameters as the runner resolves them."""
    return dict(
        s2.hot_season_loaders()[role].resolve_runtime_params(
            {"feature_type_id": str(s2.HOT_SEASON_TYPE_IDS[role]), "year": 2025}
            | params,
            {"region": setup["upstreams"]["region"]},
        )
    )


@pytest.mark.parametrize("role", ROLES)
def test_the_source_is_the_season_and_the_loaders_own_scenes(
    setup: dict[str, Any], role: str
) -> None:
    found = _source(setup, role, **FIXED)
    assert found.metadata["season"] == {"start": "2025-06-01", "end": "2025-10-01"}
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
            pinned={},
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
        assert _runtime(setup, role, **store)["monthly_tasmax"] == [20.0] * 12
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
    assert _runtime(setup, role, **FIXED).get("monthly_tasmax") is None
    _source(setup, role, **FIXED)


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


DATASET = {
    "landsat_hot_season": "Landsat images, hot season",
    "s2_hot_season": "Sentinel-2 images, hot season",
}


def _freeze_today(monkeypatch: pytest.MonkeyPatch, today: date) -> None:
    from ghsci.loaders.builtins import hot_season

    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Frozen:
            return cls(today.year, today.month, today.day, tzinfo=tz)

    monkeypatch.setattr(hot_season, "datetime", Frozen)


def _pinned_source(
    setup: dict[str, Any],
    role: str,
    pinned: dict[str, ResolvedSource],
    **params: Any,
) -> ResolvedSource:
    loader = s2.hot_season_loaders()[role]
    resolved = loader.resolve_runtime_params(
        {"feature_type_id": str(s2.HOT_SEASON_TYPE_IDS[role]), "year": 2026}
        | FIXED
        | params,
        {"region": setup["upstreams"]["region"]},
    )
    return loader.resolve_source_with_context(
        resolved,
        cache_catalog_path=None,
        cache_enabled=False,
        source_update_mode="use_available",
        pinned=pinned,
    )[""]


@pytest.mark.parametrize("role", ROLES)
def test_the_season_window_is_pinned(
    setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    _freeze_today(monkeypatch, date(2026, 9, 1))
    pin = _pinned_source(setup, role, {})
    assert pin.metadata["season"] == {"start": "2025-06-01", "end": "2025-10-01"}
    _freeze_today(monkeypatch, date(2027, 9, 1))  # the 2026 season has ended
    again = _pinned_source(setup, role, {"": pin})
    assert again.identity_sha256 == pin.identity_sha256
    assert again.metadata["season"] == pin.metadata["season"]
    # without the pin (an update check) the new season is found
    moved = _pinned_source(setup, role, {})
    assert moved.metadata["season"] == {"start": "2026-06-01", "end": "2026-10-01"}
    assert moved.source_key == pin.source_key


@pytest.mark.parametrize("role", ROLES)
def test_metadata_holds_no_stac_items(setup: dict[str, Any], role: str) -> None:
    source = _source(setup, role, **FIXED)
    assert source.metadata == {
        "scene_ids": sorted(str(i["id"]) for i in setup["scenes"][COLLECTION[role]]),
        "season": {"start": "2025-06-01", "end": "2025-10-01"},
    }


@pytest.mark.parametrize("role", ROLES)
def test_a_pinned_rerun_reads_its_scenes_by_id(
    tmp_path: Path, setup: dict[str, Any], role: str
) -> None:
    pin = _source(setup, role, **FIXED)
    ids = pin.metadata["scene_ids"]
    setup["scenes"][COLLECTION[role]].append(s2.cloudy_scene(tmp_path))
    again = _pinned_source(setup, role, {"": pin}, year=2025)
    assert again.identity_sha256 == pin.identity_sha256
    context = s2.hot_season_context(tmp_path, role, **FIXED).model_copy(
        update={"resolved_sources": {"": again}}
    )
    batch = s2.hot_season_loaders()[role]().derive(
        context, {"region": setup["upstreams"]["region"]}
    )
    assert _attrs(batch)["scene_ids"] == ids
    assert setup["bodies"][-1]["ids"] == ids


@pytest.mark.parametrize("role", ROLES)
def test_a_withdrawn_scene_is_source_pin_unavailable(
    setup: dict[str, Any], role: str
) -> None:
    from ghsci.loaders.pins import SourcePinUnavailable

    pin = _source(setup, role, **FIXED)
    setup["scenes"][COLLECTION[role]] = []
    with pytest.raises(SourcePinUnavailable) as raised:
        _pinned_source(setup, role, {"": pin}, year=2025)
    assert raised.value.dataset == DATASET[role]


@pytest.mark.parametrize("role", ROLES)
def test_the_selector_names_what_chooses_the_scenes(
    setup: dict[str, Any], role: str
) -> None:
    def key(**params: Any) -> str:
        return _source(setup, role, **FIXED | params).source_key

    base = key()
    others = [key(year=2024), key(season_start_month=7)]
    if role == "s2_hot_season":
        others.append(key(max_scene_cloud_pct=20.0))
    assert len({base, *others}) == len(others) + 1
    loader = s2.hot_season_loaders()[role]
    params = {"feature_type_id": str(s2.HOT_SEASON_TYPE_IDS[role]), "year": 2025}

    def at(bounds: tuple[float, ...]) -> str:
        selector = loader.source_selector(
            params | FIXED | {"acquisition_bounds": bounds}
        )
        return str(selector[""])

    assert at((0.0, 0.0, 1.0, 1.0)) != at((0.0, 0.0, 1.0, 2.0))


def test_the_loaders_are_optional_and_read_only_the_region() -> None:
    for role, loader in s2.hot_season_loaders().items():
        spec = loader.__loader_spec__
        assert spec.integration_role == role
        assert spec.required is False
        assert spec.upstream_loaders == ["region"]
        # read only under heat's legacy methods
        assert spec.optional_upstream_loaders == ["heat_season"]
        assert spec.produces_feature_types == [role]
