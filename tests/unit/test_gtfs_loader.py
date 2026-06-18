"""Tier 2 — GtfsLoader params + emission seam.

Heavy gtfs-kit interaction lives in
``tests/contract/test_gtfs_loader_contract.py``; here we exercise
params validation, the feature-emission shape, and the
``_compute_one_feed`` monkeypatch seam."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
import shapely.wkb
from pydantic import ValidationError
from shapely.geometry.base import BaseGeometry

from ghsci.loaders.builtins.gtfs import (
    GtfsExpectations,
    GtfsLoader,
    GtfsLoaderParams,
    _feed_has_usable_direction_ids,
    _StopRecord,
)
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.taxonomies.gtfs_vocab import (
    threshold_class_to_minutes,
    time_window_to_hhmm,
)
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)

# ---------------------------------------------------------------------
# Params validation.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_params_require_at_least_one_feed_path() -> None:
    with pytest.raises(ValidationError):
        GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[],
            representative_date="20240117",
        )


@pytest.mark.unit
def test_params_reject_malformed_representative_date() -> None:
    with pytest.raises(ValidationError):
        GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=["x.zip"],
            representative_date="2024-01-17",  # has separators
        )
    with pytest.raises(ValidationError):
        GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=["x.zip"],
            representative_date="abc",
        )


@pytest.mark.unit
def test_params_accept_known_route_types() -> None:
    p = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["x.zip"],
        representative_date="20240117",
        route_types=[0, 1, 3],  # Tram + Subway + Bus
    )
    assert p.route_types == [0, 1, 3]


@pytest.mark.unit
def test_params_reject_unknown_route_type() -> None:
    """GTFS spec extends route_type to 100-1700 (agency-specific) but
    v1 only ships 0/1/2/3/4/5/6/7/11/12. A typo (e.g. 8) MUST raise."""
    with pytest.raises(ValidationError):
        GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=["x.zip"],
            representative_date="20240117",
            route_types=[8],
        )


@pytest.mark.unit
def test_params_default_threshold_is_frequent_20() -> None:
    p = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["x.zip"],
        representative_date="20240117",
    )
    assert p.threshold_class == "frequent_20"
    assert threshold_class_to_minutes(p.threshold_class) == 20


@pytest.mark.unit
def test_params_default_window_is_weekday_am_peak_07_to_10() -> None:
    p = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["x.zip"],
        representative_date="20240117",
    )
    assert p.time_window == "weekday_am_peak"
    start, end = time_window_to_hhmm(p.time_window)
    assert start == "07:00:00"
    assert end == "10:00:00"


@pytest.mark.unit
def test_legacy_v0_parity_is_two_param_overrides() -> None:
    """Honest scope check: legacy GHSCI v0 parity is `frequent_30`
    + `legacy_no_direction_split=True`. No YAML overlay file."""
    p = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["x.zip"],
        representative_date="20240117",
        threshold_class="frequent_30",
        legacy_no_direction_split=True,
    )
    assert threshold_class_to_minutes(p.threshold_class) == 30
    assert p.legacy_no_direction_split is True


# ---------------------------------------------------------------------
# derive() seam tests — monkeypatch _compute_one_feed to inject
# synthetic _StopRecord lists.
# ---------------------------------------------------------------------


def _make_region_upstream(aoi: BaseGeometry) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    feat = FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="region",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(aoi).hex().upper(),
        name=None,
        source_record_ref="project_region",
        attributes_json={},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=feat.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [feat]},
    )


def _make_ctx(*, params: dict[str, Any], tmp_path: Path) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=params,
        started_at=datetime.now(UTC),
    )


def _stop(
    *,
    feed_id: str,
    raw_id: str,
    lon: float,
    lat: float,
    headway: float | None,
    rt: list[int] | None = None,
) -> _StopRecord:
    return _StopRecord(
        namespaced_stop_id=f"{feed_id}:{raw_id}",
        feed_id=feed_id,
        raw_stop_id=raw_id,
        geometry=sg.Point(lon, lat),
        headway_min=headway,
        num_trips=10,
        route_types=rt or [3],
        agency_ids=["agency_1"],
        interpolated=False,
    )


@pytest.fixture
def patched_loader(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[GtfsLoader, list[_StopRecord]]:
    """Inject a fixed list of _StopRecord into _compute_one_feed so
    derive() can be exercised without gtfs-kit / a real .zip."""
    inject: list[_StopRecord] = []

    def _fake_compute(
        self: GtfsLoader,
        *,
        feed_path: Path,
        params: GtfsLoaderParams,
        region_polygon: BaseGeometry,
    ) -> list[_StopRecord]:
        return [s for s in inject if s.feed_id == feed_path.stem]

    monkeypatch.setattr(GtfsLoader, "_compute_one_feed", _fake_compute)
    return GtfsLoader(), inject


@pytest.mark.unit
def test_derive_emits_one_feature_per_stop_with_full_provenance(
    patched_loader: tuple[GtfsLoader, list[_StopRecord]], tmp_path: Path
) -> None:
    loader, inject = patched_loader
    inject.append(
        _stop(feed_id="feed_a", raw_id="S1", lon=12.5, lat=45.0, headway=12.5)
    )
    inject.append(
        _stop(feed_id="feed_a", raw_id="S2", lon=12.51, lat=45.0, headway=25.0)
    )

    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    ctx = _make_ctx(
        params=GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(tmp_path / "feed_a.zip")],
            representative_date="20240117",
        ).model_dump(),
        tmp_path=tmp_path,
    )
    batch = loader.derive(ctx, {"region": region_upstream})
    assert len(batch.features) == 2

    by_stop = {f.attributes_json["stop_id"]: f for f in batch.features}
    s1 = by_stop["S1"]
    s2 = by_stop["S2"]

    # Headway recorded.
    assert s1.attributes_json["headway_min"] == 12.5
    assert s2.attributes_json["headway_min"] == 25.0

    # Threshold gate (default frequent_20 = 20 min).
    assert s1.attributes_json["passes_threshold"] is True  # 12.5 ≤ 20
    assert s2.attributes_json["passes_threshold"] is False  # 25 > 20

    # Provenance: time_window, threshold_class, representative_date,
    # split_directions, namespaced_stop_id all flow through.
    assert s1.attributes_json["time_window"] == "weekday_am_peak"
    assert s1.attributes_json["time_window_start"] == "07:00:00"
    assert s1.attributes_json["time_window_end"] == "10:00:00"
    assert s1.attributes_json["threshold_class"] == "frequent_20"
    assert s1.attributes_json["threshold_min"] == 20
    assert s1.attributes_json["representative_date"] == "20240117"
    assert s1.attributes_json["split_directions"] is True
    assert s1.attributes_json["namespaced_stop_id"] == "feed_a:S1"
    assert s1.attributes_json["feed_id"] == "feed_a"


@pytest.mark.unit
def test_legacy_no_direction_split_records_split_false(
    patched_loader: tuple[GtfsLoader, list[_StopRecord]], tmp_path: Path
) -> None:
    loader, inject = patched_loader
    inject.append(
        _stop(feed_id="feed_a", raw_id="S1", lon=12.5, lat=45.0, headway=15.0)
    )

    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    ctx = _make_ctx(
        params=GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(tmp_path / "feed_a.zip")],
            representative_date="20240117",
            legacy_no_direction_split=True,
        ).model_dump(),
        tmp_path=tmp_path,
    )
    batch = loader.derive(ctx, {"region": region_upstream})
    [f] = batch.features
    assert f.attributes_json["split_directions"] is False


@pytest.mark.unit
def test_threshold_class_frequent_30_for_legacy_parity(
    patched_loader: tuple[GtfsLoader, list[_StopRecord]], tmp_path: Path
) -> None:
    """A stop with headway 28 min passes frequent_30 (legacy v0 paper
    threshold) but not frequent_20 (v2 default). Same OSM input,
    different operator-config, different gate result — no YAML
    overlay needed."""
    loader, inject = patched_loader
    inject.append(
        _stop(feed_id="feed_a", raw_id="S1", lon=12.5, lat=45.0, headway=28.0)
    )
    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    ctx = _make_ctx(
        params=GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(tmp_path / "feed_a.zip")],
            representative_date="20240117",
            threshold_class="frequent_30",
        ).model_dump(),
        tmp_path=tmp_path,
    )
    [f] = loader.derive(ctx, {"region": region_upstream}).features
    assert f.attributes_json["passes_threshold"] is True
    assert f.attributes_json["threshold_min"] == 30


@pytest.mark.unit
def test_multi_feed_stops_get_namespaced_stop_ids(
    patched_loader: tuple[GtfsLoader, list[_StopRecord]], tmp_path: Path
) -> None:
    """R5/OTP convention: the same numeric stop_id can appear in
    different feeds; namespacing as ``{feed_id}:{stop_id}`` keeps
    them distinct in the curated table."""
    loader, inject = patched_loader
    inject.append(_stop(feed_id="metro", raw_id="S1", lon=12.5, lat=45.0, headway=10.0))
    inject.append(_stop(feed_id="bus", raw_id="S1", lon=12.51, lat=45.0, headway=15.0))
    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    ctx = _make_ctx(
        params=GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(tmp_path / "metro.zip"), str(tmp_path / "bus.zip")],
            representative_date="20240117",
        ).model_dump(),
        tmp_path=tmp_path,
    )
    batch = loader.derive(ctx, {"region": region_upstream})
    namespaced = {f.attributes_json["namespaced_stop_id"] for f in batch.features}
    assert namespaced == {"metro:S1", "bus:S1"}
    # The two features are also distinct in the curated.feature key
    # (different source_record_ref → different feature_id).
    refs = {f.source_record_ref for f in batch.features}
    assert len(refs) == 2
    ids = {f.id for f in batch.features}
    assert len(ids) == 2


@pytest.mark.unit
def test_stop_with_null_headway_does_not_pass_threshold(
    patched_loader: tuple[GtfsLoader, list[_StopRecord]], tmp_path: Path
) -> None:
    """Stops with zero in-window trips → headway_min=None → MUST NOT
    pass the threshold gate (an "infinite" headway is the worst-case,
    not the best)."""
    loader, inject = patched_loader
    inject.append(
        _stop(feed_id="feed_a", raw_id="S1", lon=12.5, lat=45.0, headway=None)
    )
    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    ctx = _make_ctx(
        params=GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(tmp_path / "feed_a.zip")],
            representative_date="20240117",
        ).model_dump(),
        tmp_path=tmp_path,
    )
    [f] = loader.derive(ctx, {"region": region_upstream}).features
    assert f.attributes_json["headway_min"] is None
    assert f.attributes_json["passes_threshold"] is False


@pytest.mark.unit
def test_expectations_default_min_features_zero() -> None:
    """Synthetic feeds may produce zero in-window stops; default
    expects 0. Real-city applies tighten via project config."""
    e = GtfsExpectations()
    assert e.expected_min_features == 0


# ---------------------------------------------------------------------
# direction_id fallback for messy real-world feeds.
# ---------------------------------------------------------------------


class _DirectionFeed:
    def __init__(
        self, direction_values: list[Any], active_services: list[str] | None = None
    ) -> None:
        import pandas as pd

        self.trips = pd.DataFrame(
            {
                "service_id": ["svc"] * len(direction_values),
                "trip_id": [f"t{i}" for i in range(len(direction_values))],
                "route_id": ["r"] * len(direction_values),
                "direction_id": direction_values,
            }
        )
        self._active_services = (
            active_services if active_services is not None else ["svc"]
        )

    def get_active_services(self, date: str) -> list[str]:
        return self._active_services


@pytest.mark.unit
def test_feed_has_usable_direction_ids_requires_non_blank_active_values() -> None:
    import pandas as pd

    feed = _DirectionFeed([None, pd.NA, ""])
    assert _feed_has_usable_direction_ids(feed, "20240117") is False

    feed = _DirectionFeed([None, "1"])
    assert _feed_has_usable_direction_ids(feed, "20240117") is True

    feed = _DirectionFeed(["1"], active_services=[])
    assert _feed_has_usable_direction_ids(feed, "20240117") is False


@pytest.mark.unit
def test_feed_has_usable_direction_ids_handles_missing_column() -> None:
    import pandas as pd

    feed = SimpleNamespace(
        trips=pd.DataFrame(
            {"service_id": ["svc"], "trip_id": ["t1"], "route_id": ["r"]}
        ),
        get_active_services=lambda date: ["svc"],
    )
    assert _feed_has_usable_direction_ids(feed, "20240117") is False


@pytest.mark.unit
def test_compute_one_feed_falls_back_when_direction_ids_all_null(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import pandas as pd

    class _StatsFeed(_DirectionFeed):
        def __init__(self, direction_values: list[Any]) -> None:
            super().__init__(direction_values)
            self.routes = pd.DataFrame(
                {"route_id": ["r"], "route_type": [3], "agency_id": ["agency_1"]}
            )
            self.stop_times = pd.DataFrame(
                {
                    "trip_id": ["t0"],
                    "stop_id": ["S1"],
                    "stop_sequence": [1],
                    "arrival_time": ["08:00:00"],
                    "departure_time": ["08:00:00"],
                }
            )
            self.stops = pd.DataFrame(
                {"stop_id": ["S1"], "stop_lon": [12.5], "stop_lat": [45.0]}
            )
            self.split_args: list[bool] = []

        def compute_stop_stats(self, **kwargs: Any) -> Any:
            self.split_args.append(kwargs["split_directions"])
            return pd.DataFrame({"stop_id": ["S1"], "mean_headway": [10.0]})

    feed = _StatsFeed([None])
    monkeypatch.setitem(
        sys.modules,
        "gtfs_kit",
        SimpleNamespace(read_feed=lambda path, dist_units: feed),
    )

    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(tmp_path / "feed_a.zip")],
        representative_date="20240117",
    )
    records = list(
        GtfsLoader()._compute_one_feed(
            feed_path=tmp_path / "feed_a.zip",
            params=params,
            region_polygon=sg.box(12.0, 44.5, 13.0, 45.5),
        )
    )

    assert feed.split_args == [False]
    assert records[0].split_directions is False


@pytest.mark.unit
def test_compute_one_feed_keeps_direction_split_when_direction_ids_exist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import pandas as pd

    class _StatsFeed(_DirectionFeed):
        def __init__(self) -> None:
            super().__init__(["0"])
            self.routes = pd.DataFrame(
                {"route_id": ["r"], "route_type": [3], "agency_id": ["agency_1"]}
            )
            self.stop_times = pd.DataFrame(
                {
                    "trip_id": ["t0"],
                    "stop_id": ["S1"],
                    "stop_sequence": [1],
                    "arrival_time": ["08:00:00"],
                    "departure_time": ["08:00:00"],
                }
            )
            self.stops = pd.DataFrame(
                {"stop_id": ["S1"], "stop_lon": [12.5], "stop_lat": [45.0]}
            )
            self.split_args: list[bool] = []

        def compute_stop_stats(self, **kwargs: Any) -> Any:
            self.split_args.append(kwargs["split_directions"])
            return pd.DataFrame(
                {"stop_id": ["S1"], "direction_id": ["0"], "mean_headway": [10.0]}
            )

    feed = _StatsFeed()
    monkeypatch.setitem(
        sys.modules,
        "gtfs_kit",
        SimpleNamespace(read_feed=lambda path, dist_units: feed),
    )

    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(tmp_path / "feed_a.zip")],
        representative_date="20240117",
    )
    records = list(
        GtfsLoader()._compute_one_feed(
            feed_path=tmp_path / "feed_a.zip",
            params=params,
            region_polygon=sg.box(12.0, 44.5, 13.0, 45.5),
        )
    )

    assert feed.split_args == [True]
    assert records[0].split_directions is True


# ---------------------------------------------------------------------
# _interpolate_stop_times — index-alignment regression (Phase 2 / F8).
# ---------------------------------------------------------------------


class _FakeFeed:
    """Minimal gtfs-kit Feed stand-in exposing ``stop_times`` + ``copy``."""

    def __init__(self, stop_times: Any) -> None:
        self.stop_times = stop_times

    def copy(self) -> _FakeFeed:
        return _FakeFeed(self.stop_times.copy())


@pytest.mark.unit
def test_interpolate_stop_times_aligns_per_row() -> None:
    """Interleaved trips (file order != grouped order) used to scramble
    interpolated times: ``groupby(...).reset_index()`` produced a fresh
    order-shuffled index that pandas label-aligned against the original
    ``stop_times``. The fix keeps each row's identity, so each null fills
    from its OWN trip's neighbours."""
    import pandas as pd

    from ghsci.loaders.builtins.gtfs import _interpolate_stop_times

    # Trips A and B interleaved by row; the middle stop of each trip is
    # null and must interpolate to that trip's own midpoint.
    st = pd.DataFrame(
        {
            "trip_id": ["B", "A", "B", "A", "B", "A"],
            "stop_sequence": [1, 1, 2, 2, 3, 3],
            "arrival_time": [
                "08:00:00",
                "09:00:00",
                None,
                None,
                "08:10:00",
                "09:30:00",
            ],
            "departure_time": [
                "08:00:00",
                "09:00:00",
                None,
                None,
                "08:10:00",
                "09:30:00",
            ],
        }
    )
    new_feed, did_interpolate = _interpolate_stop_times(_FakeFeed(st))

    assert did_interpolate is True
    res = new_feed.stop_times.set_index(["trip_id", "stop_sequence"])
    # Each trip's middle stop fills from its OWN neighbours (equal-spaced
    # linear over 3 stops → midpoint), not the other trip's.
    assert res.loc[("B", 2), "arrival_time"] == "08:05:00"
    assert res.loc[("A", 2), "arrival_time"] == "09:15:00"
    assert res.loc[("B", 2), "departure_time"] == "08:05:00"
    assert res.loc[("A", 2), "departure_time"] == "09:15:00"
    # Non-null rows untouched.
    assert res.loc[("A", 1), "arrival_time"] == "09:00:00"
    assert res.loc[("B", 3), "arrival_time"] == "08:10:00"


# ---- F23: in-window trip counts use seconds, not string compare ----------


@pytest.mark.unit
def test_in_window_counts_handle_non_zero_padded_times() -> None:
    """A feed with a non-zero-padded departure ("9:30:00") must count in
    the AM-peak window [07:00:00, 10:00:00). String comparison ranked
    "9:30:00" > "10:00:00" and silently dropped it."""
    import pandas as pd

    from ghsci.loaders.builtins.gtfs import _compute_in_window_trip_counts

    class _WindowFeed:
        def __init__(self) -> None:
            self.trips = pd.DataFrame({"service_id": ["s1"], "trip_id": ["t1"]})
            self.stop_times = pd.DataFrame(
                {
                    "trip_id": ["t1", "t1"],
                    "stop_id": ["A", "B"],
                    "departure_time": ["9:30:00", "11:00:00"],  # B is out of window
                    "arrival_time": ["9:30:00", "11:00:00"],
                }
            )

        def get_active_services(self, date: str) -> list[str]:
            return ["s1"]

    counts = _compute_in_window_trip_counts(
        feed=_WindowFeed(),
        representative_date="20240117",
        time_start="07:00:00",
        time_end="10:00:00",
    )
    assert counts == {"A": 1}


def test_external_file_reports_one_per_feed() -> None:
    """Raw-zone inventory: one gtfs.zip report per configured feed."""
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    reports = GtfsLoader.external_file_reports(
        {"feed_paths": ["/feeds/a.zip", "/feeds/b.zip"]}
    )
    assert [str(r.path) for r in reports] == ["/feeds/a.zip", "/feeds/b.zip"]
    assert all(r.format == "gtfs.zip" for r in reports)
    assert GtfsLoader.external_file_reports({}) == []


@pytest.mark.unit
def test_derive_caches_stop_records_and_force_refresh_recomputes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Tier-2 stats cache: the expensive per-feed gtfs-kit compute runs once;
    a rebuild with unchanged inputs reuses the cached stop records. force_refresh
    recomputes."""
    computes = {"n": 0}

    def _fake_compute(
        self: GtfsLoader,
        *,
        feed_path: Path,
        params: GtfsLoaderParams,
        region_polygon: BaseGeometry,
    ) -> list[_StopRecord]:
        computes["n"] += 1
        return [
            _stop(feed_id=feed_path.stem, raw_id="S1", lon=12.5, lat=45.0, headway=5.0)
        ]

    monkeypatch.setattr(GtfsLoader, "_compute_one_feed", _fake_compute)

    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    base_params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(tmp_path / "feed_a.zip")],
        representative_date="20240117",
    ).model_dump()

    def _derive(*, force: bool) -> Any:
        # Shared artifact_dir so the Tier-2 cache persists across the two runs.
        ctx = _make_ctx(params=base_params, tmp_path=tmp_path).model_copy(
            update={"artifact_dir": tmp_path / "artifacts", "force_refresh": force}
        )
        return GtfsLoader().derive(ctx, {"region": region_upstream})

    b1 = _derive(force=False)
    assert computes["n"] == 1
    assert len(b1.features) == 1
    # Rebuild, unchanged inputs → cache HIT, no recompute, same feature.
    b2 = _derive(force=False)
    assert computes["n"] == 1
    assert b2.features[0].attributes_json["headway_min"] == 5.0
    # force_refresh → recompute.
    _derive(force=True)
    assert computes["n"] == 2
