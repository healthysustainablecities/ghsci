"""The hot-season composites under heat's legacy methods (``legacy_open``,
``legacy_ee``): legacy's season (from ``heat_season``), sources and two grids."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from ghsci.imagery import heat_ee, landsat, legacy_grid, legacy_heat, sentinel2
from ghsci.imagery.layers import Layer
from ghsci.loaders.builtins.hot_season import LandsatHotSeasonLoader, S2HotSeasonLoader
from ghsci.loaders.types import ResolvedSource
from ghsci.settings.deployment import UsgsSettings
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

WINDOW = ["2025-07-01", "2025-11-01"]
LOADERS = {
    "landsat_hot_season": LandsatHotSeasonLoader,
    "s2_hot_season": S2HotSeasonLoader,
}
FIXED = {
    "feature_type_id": "00000000-0000-0000-0000-000000000007",
    "year": 2025,
    "season": "fixed",
    "season_start_month": 6,
    "acquisition_bounds": (7.6, 45.0, 7.7, 45.1),
}


def test_reviewed_selector_digest_is_unchanged() -> None:
    """Computed before the legacy routes existed: a reviewed project keeps its pins."""
    assert LandsatHotSeasonLoader.source_selector(FIXED)[""] == (
        "58e9247dc095f6fd43a3ad9b9769cff4649ab247314672bcc34df5706d175810"
    )
    assert S2HotSeasonLoader.source_selector(FIXED)[""] == (
        "ec1932915d2af10fbf81f0d1a55cecd8d68295a8f0c52c48827609878e305b65"
    )
    climate = FIXED | {"season": "chelsa_tasmax", "monthly_tasmax": list(range(12))}
    assert LandsatHotSeasonLoader.source_selector(climate)[""] == (
        "5ab50d8de09bbca5a856458bd50d87a5087735b44f3c6801547c42451165890d"
    )


# --- legacy -----------------------------------------------------------------------------


def _region(buffer_m: float = 1600) -> Any:
    return s2.upstream(
        "region",
        [
            s2.feature("region", "project_region", s2.utm_box(0, 400)),
            s2.feature(
                "region",
                "project_region_buffered",
                s2.utm_box(-buffer_m, 400 + buffer_m),
            ),
        ],
    )


def _season(window: list[str] = WINDOW, scale_m: float = 100.0) -> Any:
    sentinel = s2.feature("heat_season", "heat_season", s2.utm_box(0, 400))
    sentinel = sentinel.model_copy(
        update={"attributes_json": {"window": window, "scale_m": scale_m}}
    )
    return s2.upstream("heat_season", [sentinel])


def _params(role: str, method: str = "legacy_open", **extra: Any) -> dict[str, Any]:
    return {
        "feature_type_id": str(s2.HOT_SEASON_TYPE_IDS[role]),
        "year": 2025,
        "method": method,
        "metric_crs": s2.CRS,
        "acquisition_region_record_ref": "project_region_buffered",
    } | extra


def _resolved(
    role: str,
    method: str = "legacy_open",
    season: Any = None,
    region: Any = None,
    **extra: Any,
) -> dict[str, Any]:
    return LOADERS[role].resolve_runtime_params(
        _params(role, method, **extra),
        {"region": region or _region(), "heat_season": season or _season()},
    )


@pytest.fixture
def no_usgs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(UsgsSettings, "credentials", lambda self: None)


@pytest.mark.parametrize("role", list(LOADERS))
def test_legacy_route_without_season_is_refused(role: str) -> None:
    with pytest.raises(ValueError, match=f"{role} under legacy_open needs heat_season"):
        LOADERS[role].resolve_runtime_params(_params(role), {"region": _region()})
    with pytest.raises(ValueError, match="metric_crs"):
        LOADERS[role].resolve_runtime_params(
            _params(role) | {"metric_crs": None},
            {"region": _region(), "heat_season": _season()},
        )


@pytest.mark.parametrize("role", list(LOADERS))
def test_legacy_route_reads_no_climate(
    role: str, monkeypatch: pytest.MonkeyPatch, no_usgs: None
) -> None:
    from ghsci.imagery import chelsa

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the legacy routes take heat_season's window")

    monkeypatch.setattr(chelsa, "kept_monthly_tasmax", refuse)
    resolved = _resolved(role)
    assert resolved["window"] == tuple(WINDOW) or list(resolved["window"]) == WINDOW
    assert resolved["legacy_scale_m"] == 100.0


def test_selector_moves_with_method_crs_scale_window_albedo(no_usgs: None) -> None:
    role = "landsat_hot_season"
    loader = LOADERS[role]
    base = _resolved(role)
    assert base["albedo_source"] == "sr"
    variants = [
        _resolved(role, "legacy_ee"),
        _resolved(role, metric_crs="EPSG:5635"),
        _resolved(role, season=_season(scale_m=1000.0)),
        _resolved(role, season=_season(["2025-06-01", "2025-10-01"])),
        base | {"albedo_source": "toa"},
        base | {"method": "reviewed"},
    ]
    selectors = {loader.source_selector(v)[""] for v in variants}
    assert loader.source_selector(base)[""] not in selectors
    assert len(selectors) == len(variants)


def test_s2_selector_ignores_usgs_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(UsgsSettings, "credentials", lambda self: None)
    without = _resolved("s2_hot_season")
    monkeypatch.setattr(UsgsSettings, "credentials", lambda self: ("u", "t"))
    with_it = _resolved("s2_hot_season")
    assert without["albedo_source"] is None and with_it["albedo_source"] is None
    assert (
        S2HotSeasonLoader.source_selector(without)[""]
        == S2HotSeasonLoader.source_selector(with_it)[""]
    )


def test_absent_usgs_credential_means_surface_reflectance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(UsgsSettings, "credentials", lambda self: None)
    assert _resolved("landsat_hot_season")["albedo_source"] == "sr"
    monkeypatch.setattr(UsgsSettings, "credentials", lambda self: ("u", "t"))
    assert _resolved("landsat_hot_season")["albedo_source"] == "toa"
    assert _resolved("landsat_hot_season", "legacy_ee")["albedo_source"] == "toa"


# --- building ---------------------------------------------------------------------------


def _layers(keys: tuple[str, ...], grids: dict[str, Any]) -> Any:
    return {
        key: {
            name: (np.full(p.x.shape, 1.5), np.ones(p.x.shape))
            for name, p in grids.items()
        }
        for key in keys
    }


@pytest.fixture
def open_data(monkeypatch: pytest.MonkeyPatch, no_usgs: None) -> dict[str, list[Any]]:
    """The open route's searches and readers, counted."""
    calls: dict[str, list[Any]] = {"search": [], "read": [], "by_id": []}
    item = {"id": "LC08_A", "properties": {"platform": "landsat-8"}}
    tile = {"id": "S2B_A", "properties": {}}

    def search(*args: Any) -> list[dict[str, Any]]:
        calls["search"].append(args)
        return [item]

    def s2_search(*args: Any) -> list[dict[str, Any]]:
        calls["search"].append(args)
        return [tile]

    def by_id(*args: Any) -> list[dict[str, Any]]:
        calls["by_id"].append(args)
        return [item]

    def s2_by_id(*args: Any) -> list[dict[str, Any]]:
        calls["by_id"].append(args)
        return [tile]

    def season(keys: tuple[str, ...]) -> Any:
        def read(items: Any, grids: Any, **kwargs: Any) -> Any:
            calls["read"].append((items, kwargs))
            return _layers(keys, grids), {}

        return read

    monkeypatch.setattr(landsat, "search", search)
    monkeypatch.setattr(landsat, "items_by_id", lambda ids: by_id(ids))
    monkeypatch.setattr(landsat, "listed_by_usgs", lambda *a: [])
    monkeypatch.setattr(landsat, "missing_from_planetary", lambda *a, **k: [])
    monkeypatch.setattr(sentinel2, "search", s2_search)
    monkeypatch.setattr(sentinel2, "items_by_id", s2_by_id)
    monkeypatch.setattr(legacy_heat, "landsat_season", season(("lst", "albedo")))
    monkeypatch.setattr(legacy_heat, "sentinel2_season", season(("ndvi", "ndbi")))
    return calls


def _run(
    tmp_path: Path,
    role: str,
    resolved: dict[str, Any],
    pin: ResolvedSource | None = None,
    region: Any = None,
) -> tuple[Any, ResolvedSource]:
    loader = LOADERS[role]
    source = loader.resolve_source_with_context(
        resolved,
        cache_catalog_path=None,
        cache_enabled=True,
        source_update_mode="use_available",
        pinned={"": pin} if pin else {},
    )[""]
    ctx = s2.context(tmp_path, **resolved)
    ctx = ctx.model_copy(update={"resolved_sources": {"": source}})
    upstreams = {"region": region or _region(), "heat_season": _season()}
    return loader().derive(ctx, upstreams), source


@pytest.mark.parametrize(
    ("role", "bands"),
    [
        ("landsat_hot_season", ["lst", "lst_mask", "albedo", "albedo_mask"]),
        ("s2_hot_season", ["ndvi", "ndvi_mask", "ndbi", "ndbi_mask"]),
    ],
)
def test_open_route_writes_two_grids(
    tmp_path: Path, role: str, bands: list[str], open_data: dict[str, list[Any]]
) -> None:
    batch, source = _run(tmp_path, role, _resolved(role))
    (feature,) = batch.features
    layer = Layer(meta=feature.attributes_json)
    assert layer.meta["bands"] == bands
    assert layer.period == WINDOW
    assert layer.meta["method"] == "legacy_open"
    assert set(layer.meta["grid"]) == {"cells", "lattice"}
    assert layer.path is not None and layer.path.name == "cells.tif"
    assert layer.file("lattice").exists()
    assert legacy_grid.read_grids(layer)[bands[0]]["cells"][0][0, 0] == 1.5
    assert len(open_data["search"]) == 1 and source.metadata["season"] == {
        "start": WINDOW[0],
        "end": WINDOW[1],
    }


def test_legacy_rerun_reuses_layer(
    tmp_path: Path, open_data: dict[str, list[Any]]
) -> None:
    role = "s2_hot_season"
    resolved = _resolved(role)
    first, pin = _run(tmp_path, role, resolved)
    searched, read = len(open_data["search"]), len(open_data["read"])
    again, same = _run(tmp_path, role, resolved, pin)
    assert same is pin
    assert len(open_data["search"]) == searched and len(open_data["read"]) == read
    assert again.features[0].attributes_json == first.features[0].attributes_json


def test_ee_route_builds_from_pinned_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_usgs: None
) -> None:
    built: list[Any] = []
    monkeypatch.setattr(heat_ee, "geometries", lambda region, buffered: "g")
    monkeypatch.setattr(heat_ee, "scene_ids", lambda sensor, window, g: [f"{sensor}_1"])
    monkeypatch.setattr(heat_ee, "held", lambda sensor, window, g, ids: ids)

    def build(layer: str, window: Any, g: Any, ids: Any, grids: Any, dest: Path) -> Any:
        built.append((layer, tuple(window), ids))
        points = {n: legacy_grid.grids(*_metric(), s2.CRS, 100.0)[n] for n in grids}
        return legacy_grid.write_grids(
            _layers(heat_ee.BANDS[layer], points), points, dest
        )

    monkeypatch.setattr(heat_ee, "build", build)
    batch, source = _run(
        tmp_path, "landsat_hot_season", _resolved("landsat_hot_season", "legacy_ee")
    )
    assert source.provider == "earth_engine"
    assert built == [
        (
            "landsat",
            tuple(WINDOW),
            {"landsat_lst": ["landsat_lst_1"], "landsat_toa": ["landsat_toa_1"]},
        )
    ]
    assert batch.features[0].attributes_json["method"] == "legacy_ee"
    assert batch.features[0].attributes_json["scene_ids_by_collection"] == {
        "landsat_lst": ["landsat_lst_1"],
        "landsat_toa": ["landsat_toa_1"],
    }


def test_layer_names_its_collections(
    tmp_path: Path, open_data: dict[str, list[Any]]
) -> None:
    role = "s2_hot_season"
    batch, source = _run(tmp_path, role, _resolved(role))
    attrs = batch.features[0].attributes_json
    assert attrs["scene_ids_by_collection"] == source.metadata["scene_ids"]
    assert list(attrs["scene_ids_by_collection"]) == ["sentinel2"]


def _metric() -> tuple[Any, Any]:
    from ghsci.spatial.geo import reproject

    region = reproject(s2.utm_box(0, 400), src_crs="EPSG:4326", dst_crs=s2.CRS)
    buffered = reproject(s2.utm_box(-1600, 2000), src_crs="EPSG:4326", dst_crs=s2.CRS)
    return region, buffered


def test_a_withdrawn_pinned_scene_stops_the_legacy_route(
    tmp_path: Path, open_data: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.loaders.pins import SourcePinUnavailable

    role = "s2_hot_season"
    resolved = _resolved(role)
    _, pin = _run(tmp_path, role, resolved)
    monkeypatch.setattr(sentinel2, "items_by_id", lambda *a: [])
    with pytest.raises(SourcePinUnavailable):
        _run(tmp_path, role, resolved, pin)


def test_another_buffer_is_another_file(
    tmp_path: Path, open_data: dict[str, list[Any]]
) -> None:
    """The same scenes and window over a moved buffer: legacy's grids moved, so the
    file is another one."""
    role = "s2_hot_season"
    first, _ = _run(tmp_path, role, _resolved(role))
    wider = _region(3200)
    moved, _ = _run(tmp_path, role, _resolved(role, region=wider), region=wider)
    key = [b.features[0].attributes_json["layer_key"] for b in (first, moved)]
    assert key[0] != key[1]


def test_usgs_scenes_are_part_of_the_pin(
    tmp_path: Path, open_data: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With an account the albedo reads USGS's scenes: one more listed is another
    pin, so an update check brings it in."""
    role = "landsat_hot_season"
    monkeypatch.setattr(UsgsSettings, "credentials", lambda self: ("u", "t"))
    resolved = _resolved(role)

    def identity(listed: list[str]) -> str:
        monkeypatch.setattr(
            landsat, "listed_by_usgs", lambda *a: [{"id": i} for i in listed]
        )
        return (
            LOADERS[role]
            .resolve_source_with_context(
                resolved,
                cache_catalog_path=None,
                cache_enabled=True,
                source_update_mode="use_available",
                pinned={},
            )[""]
            .identity_sha256
        )

    assert identity(["LC08_U1"]) != identity(["LC08_U1", "LC08_U2"])
