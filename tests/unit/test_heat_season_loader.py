"""``heat_season``: legacy's hottest four months, found once and pinned."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from ghsci.imagery import heat_ee, modis
from ghsci.loaders.builtins._layer_roles import scale_of, window_of
from ghsci.loaders.builtins.heat_season import HeatSeasonLoader
from ghsci.loaders.types import ResolvedSource
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

#: Hottest from July: the season is July to October.
MONTHLY = [0.0, 1, 2, 3, 4, 5, 30, 31, 32, 33, 6, 7]
WINDOW = ("2025-07-01", "2025-11-01")
AFTER = date(2026, 1, 15)


def _region(width_m: float = 400.0) -> Any:
    return s2.upstream(
        "region",
        [
            s2.feature("region", "project_region", s2.utm_box(0, width_m)),
            s2.feature(
                "region", "project_region_buffered", s2.utm_box(-1600, width_m + 1600)
            ),
        ],
    )


def _params(method: str = "legacy_open", **extra: Any) -> dict[str, Any]:
    return {
        "feature_type_id": str(s2.HOT_SEASON_TYPE_IDS["landsat_hot_season"]),
        "year": 2025,
        "method": method,
        "metric_crs": s2.CRS,
        "acquisition_region_record_ref": "project_region_buffered",
    } | extra


def _resolved(method: str = "legacy_open", **extra: Any) -> dict[str, Any]:
    return HeatSeasonLoader.resolve_runtime_params(
        _params(method, **extra), {"region": _region()}
    )


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def search(bbox: tuple[float, ...], year: int) -> list[dict[str, Any]]:
        return [{"year": year}]

    def fake(
        items: list[dict[str, Any]], region: Any, simplified: Any, crs: str, **kw: Any
    ) -> list[float]:
        calls.append({"crs": crs, "year": items[0]["year"]} | kw)
        return MONTHLY

    monkeypatch.setattr(modis, "search", search)
    monkeypatch.setattr(modis, "monthly_day_max", fake)
    return calls


def _source(
    params: dict[str, Any], today: date = AFTER, pin: Any = None
) -> ResolvedSource:
    p = HeatSeasonLoader.PARAMS.model_validate(params)
    return HeatSeasonLoader._source(p, today, pin)


def test_season_is_the_hottest_four_months(kept: list[dict[str, Any]]) -> None:
    source = _source(_resolved())
    assert source.metadata["window"] == list(WINDOW)
    assert source.metadata["monthly"] == MONTHLY
    assert source.provider == "stac"
    assert kept[0]["crs"] == s2.CRS and kept[0]["year"] == 2025


def test_small_region_season_reads_modis_at_100m(kept: list[dict[str, Any]]) -> None:
    resolved = _resolved()  # a 400 m square: under 25 km²
    assert resolved["scale_m"] == 100.0
    _source(resolved)
    assert kept[0]["scale_m"] == 100.0
    import geopandas as gpd
    from shapely.geometry import box

    square = box(s2.WEST, s2.NORTH - 6000, s2.WEST + 6000, s2.NORTH)  # 36 km²
    wide = gpd.GeoSeries([square], crs=s2.CRS).to_crs(4326).iloc[0]
    region = s2.upstream(
        "region",
        [
            s2.feature("region", "project_region", wide),
            s2.feature("region", "project_region_buffered", wide.buffer(0.02)),
        ],
    )
    large = HeatSeasonLoader.resolve_runtime_params(_params(), {"region": region})
    assert large["scale_m"] == 1000.0


def test_ee_route_reads_monthly_from_earth_engine(
    monkeypatch: pytest.MonkeyPatch, kept: list[dict[str, Any]]
) -> None:
    asked: list[tuple[int, float]] = []
    monkeypatch.setattr(heat_ee, "geometries", lambda region, buffered: "g")

    def monthly(g: Any, year: int, scale_m: float) -> list[float]:
        asked.append((year, scale_m))
        return MONTHLY

    monkeypatch.setattr(heat_ee, "monthly_day_max", monthly)
    source = _source(_resolved("legacy_ee"))
    assert source.provider == "earth_engine"
    assert source.metadata["window"] == list(WINDOW)
    assert asked == [(2025, 100.0)] and kept == []


def test_pinned_season_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a pinned season reads nothing")

    monkeypatch.setattr(modis, "search", refuse)
    monkeypatch.setattr(heat_ee, "monthly_day_max", refuse)
    resolved = _resolved()
    pin = ResolvedSource(
        source_key=HeatSeasonLoader.source_selector(resolved)[""],
        provider="stac",
        source_uri="x",
        identity_sha256="0" * 64,
        resolved_at=datetime.now(UTC),
        metadata={"window": list(WINDOW), "monthly": MONTHLY, "scale_m": 100.0},
    )
    assert _source(resolved, pin=pin) is pin


def test_unfinished_season_is_refused(kept: list[dict[str, Any]]) -> None:
    with pytest.raises(ValueError, match="2025-07-01.*2025-11-01.*not ended"):
        _source(_resolved(), today=date(2025, 10, 31))
    assert _source(_resolved(), today=date(2025, 11, 1)).metadata["window"] == list(
        WINDOW
    )


def test_selector_moves_with_method_year_crs_scale_region() -> None:
    base = HeatSeasonLoader.source_selector(_resolved())[""]
    moved = [
        _resolved("legacy_ee"),
        _resolved(year=2024),
        _resolved(metric_crs="EPSG:3857"),
        _resolved() | {"scale_m": 1000.0},
        HeatSeasonLoader.resolve_runtime_params(_params(), {"region": _region(600.0)}),
    ]
    selectors = {HeatSeasonLoader.source_selector(p)[""] for p in moved}
    assert base not in selectors and len(selectors) == len(moved)
    # where files live is not what chooses the season
    assert HeatSeasonLoader.source_selector(_resolved(fetch_cache_dir="/x"))[""] == base


def test_sentinel_carries_the_window(
    tmp_path: Path, kept: list[dict[str, Any]]
) -> None:
    resolved = _resolved()
    ctx = s2.context(tmp_path, **resolved)
    ctx = ctx.model_copy(update={"resolved_sources": {"": _source(resolved)}})
    batch = HeatSeasonLoader().derive(ctx, {"region": _region()})
    (feature,) = batch.features
    assert feature.type_slug == "heat_season" and batch.required_artifacts == []
    result = s2.upstream("heat_season", list(batch.features))
    assert window_of(result) == WINDOW
    assert scale_of(result) == 100.0


def test_no_season_feature_is_named() -> None:
    with pytest.raises(ValueError, match="heat_season"):
        window_of(s2.upstream("heat_season", []))


def test_the_season_is_kept_once_per_region_year_and_scale(
    tmp_path: Path, kept: list[dict[str, Any]]
) -> None:
    """Kept in the shared download store; another year or region is read anew."""
    store = {
        "fetch_cache_dir": str(tmp_path / "cache"),
        "fetch_cache_catalog_path": str(tmp_path / "catalog.sqlite"),
    }

    def monthly(**extra: Any) -> list[float]:
        p = HeatSeasonLoader.PARAMS.model_validate(_resolved(**store, **extra))
        return HeatSeasonLoader._monthly(p)

    assert monthly() == monthly() == MONTHLY
    monthly(year=2024)
    wider = HeatSeasonLoader.resolve_runtime_params(
        _params(**store), {"region": _region(800.0)}
    )
    HeatSeasonLoader._monthly(HeatSeasonLoader.PARAMS.model_validate(wider))
    assert [c["year"] for c in kept] == [2025, 2024, 2025]
    assert list((tmp_path / "cache" / "modis_season").iterdir())


def test_without_a_store_the_season_is_read_each_time(
    kept: list[dict[str, Any]],
) -> None:
    p = HeatSeasonLoader.PARAMS.model_validate(_resolved())
    HeatSeasonLoader._monthly(p)
    HeatSeasonLoader._monthly(p)
    assert len(kept) == 2
