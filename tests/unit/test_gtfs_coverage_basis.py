"""Tier 1 — a stop's service coverage, as the GTFS loader stores and reduces it.

The legacy methodologies store the share of the analysed days with service in either
direction (1.0 on a single day). The loader's ``reported_service`` model, which measures
the direction whose headway is reported, needs the ``gtfs_kit`` headway model.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd
import pytest
import shapely.geometry as sg

from ghsci.indicators.builtins.accessibility import _matches_predicate
from ghsci.indicators.builtins.destinations import ROUTED
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins.gtfs import (
    GtfsLoader,
    GtfsLoaderParams,
    _stop_record_from_json,
    _stop_record_to_json,
    _StopRecord,
    reduce_stop_stats,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from tests.unit.test_gtfs_legacy_corrected import _feed, _line, _zipped
from tests.unit.test_gtfs_loader import _make_ctx, _make_region_upstream
from tests.unit.test_gtfs_review_coverage import AREA, MON_TO_FRI, _calendar

pytestmark = pytest.mark.unit

WEEK = {"representative_date": "20260105", "date_range": ["20260105", "20260110"]}
"""Monday 5 to Friday 9 January 2026 (the range is end-exclusive)."""
EVERY_10 = [7 * 60 + 10 * k for k in range(10)]  # 07:00 ... 08:30
HOURLY = [7 * 60, 8 * 60, 9 * 60]
DEST = {str(d.criterion): d for d in ROUTED if d.predicate_kind == "headway_le"}
NEW_ATTRIBUTES = {"coverage_basis_days", "coverage_unmeasured"}


def _resolved(methodology: str, feed: Path, **entry: Any) -> dict[str, Any]:
    """The GTFS loader's params for a project of ``methodology`` with this one
    timetable, as the resolver shapes them."""
    from ghsci.orchestration import validate_static_apply_config
    from ghsci.orchestration.resolver.apply_provisioning import Provisioned
    from ghsci.orchestration.resolver.apply_resolution import _shape_apply_args
    from ghsci.settings import DatasetMetadata, SourceSelection
    from ghsci.storage.ids import DataSourceId, FeatureTypeId
    from ghsci.testing import (
        make_osm_source,
        make_population_source,
        make_project_config,
    )

    cfg = make_project_config(
        osm=make_osm_source(),
        population=make_population_source(
            params={"source_path": "pop.tif", "validate_as_cog": False}
        ),
        methodology=methodology,
        gtfs=[
            SourceSelection(
                loader="gtfs_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="Test GTFS feed",
                    attribution="Test agency",
                    license="CC-BY-4.0",
                    citations=["Test agency 2026"],
                ),
                params={"source_path": str(feed), **entry},
            )
        ],
    )
    slugs = ["region", "grid_cell", "network", "sample_point", "poi", "open_space"]
    roles = ["region", "raster_grid", "osm", "network", "sample_point", "poi"]
    provisioned = Provisioned(
        feature_type_ids={
            s: FeatureTypeId(uuid4())
            for s in [
                *slugs,
                "pt_stop",
                "ndvi_year",
                "heat_season",
                "landsat_hot_season",
                "s2_hot_season",
            ]
        },
        sources={r: DataSourceId(uuid4()) for r in [*roles, "open_space", "gtfs"]},
    )
    args = _shape_apply_args(
        cfg,
        provisioned,
        validate_static_apply_config(cfg),
        population_cache_dir=feed.parent,
        gtfs_cache_dir=None,
        transitland_api_key=None,
        network_builder_backend=None,
    )
    return dict(args.params_by_role["gtfs"])


def _stops(
    methodology: str, feed: Path, tmp_path: Path, **entry: Any
) -> dict[str, FeatureWrite]:
    """The ``pt_stop`` features a project of ``methodology`` stores, by stop id."""
    params = _resolved(methodology, feed, **entry)
    batch = GtfsLoader().derive(
        _make_ctx(params=params, tmp_path=tmp_path / methodology),
        {"region": _make_region_upstream(AREA)},
    )
    return {f.attributes_json["stop_id"]: f for f in batch.features}


def _frequent(stop: Any, methodology: str, criterion: str = "20") -> bool:
    return _matches_predicate(stop, DEST[criterion], resolve_methodology(methodology))


def _two_way(tmp_path: Path) -> Path:
    """A - B - C: towards C every 10 minutes from 07:00 on Mondays only (direction 0),
    towards A every hour from 07:00 every weekday (direction 1)."""
    out_trips, out_times = _line(
        "o", ["A", "B", "C"], EVERY_10, direction=0.0, service="MON"
    )
    in_trips, in_times = _line(
        "i", ["C", "B", "A"], HOURLY, direction=1.0, service="WK"
    )
    feed = _feed(
        out_trips + in_trips,
        out_times + in_times,
        calendar=[_calendar("MON", monday=1), _calendar("WK", **MON_TO_FRI)],
    )
    return _zipped(feed, tmp_path / "two_way.zip")


def _every_weekday(tmp_path: Path, *, end: int = 20261231) -> Path:
    trips, times = _line("w", ["A", "B"], EVERY_10, service="WK")
    feed = _feed(trips, times, calendar=[_calendar("WK", end=end, **MON_TO_FRI)])
    return _zipped(feed, tmp_path / f"weekdays_{end}.zip")


# ---------------------------------------------------------------------
# What stays as it was.
# ---------------------------------------------------------------------


@pytest.mark.parametrize("methodology", ["legacy_v0", "legacy_v4_16"])
def test_the_legacy_methodologies_store_the_coverage_they_did(
    tmp_path: Path, methodology: str
) -> None:
    """No gate reads coverage under them, and their stops are stored as before: the share
    of the days with service in either direction, 1.0 on a single day, and no new
    attribute."""
    window = {"time_window": "weekday_am_peak"}
    b = _stops(methodology, _two_way(tmp_path), tmp_path, **WEEK, **window)["B"]
    assert b.attributes_json["service_coverage"] == pytest.approx(1.0)
    assert NEW_ATTRIBUTES.isdisjoint(b.attributes_json)
    assert _frequent(b, methodology)
    one_day = _stops(
        methodology,
        _every_weekday(tmp_path),
        tmp_path / "one_day",
        representative_date="20260105",
        **window,
    )["A"]
    assert one_day.attributes_json["service_coverage"] == pytest.approx(1.0)
    assert NEW_ATTRIBUTES.isdisjoint(one_day.attributes_json)
    assert _frequent(one_day, methodology)


def test_the_reported_service_coverage_is_measured_for_the_gtfs_kit_headway_only() -> (
    None
):
    with pytest.raises(ValueError, match="gtfs_kit"):
        GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=["x.zip"],
            representative_date="20260105",
            headway_model="legacy",
            coverage_model="reported_service",
        )


# ---------------------------------------------------------------------
# The reduction.
# ---------------------------------------------------------------------


def _per_date(rows: list[tuple[str, int, str, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        rows, columns=["stop_id", "direction_id", "date", "mean_headway"]
    )


def test_the_reduction_reports_the_coverage_of_the_lowest_directions_days() -> None:
    days = ["20260105", "20260106", "20260107", "20260108", "20260109"]
    stats = _per_date(
        [("B", 0, days[0], 10.0)]
        + [("B", 1, d, 60.0) for d in days]
        # C: two directions as frequent, the better covered one counts.
        + [("C", 0, days[0], 10.0)]
        + [("C", 1, d, 10.0) for d in days[:4]]
        # D: no headway in either direction (one departure each day): its best
        # covered direction.
        + [("D", 0, d, float("nan")) for d in days[:2]]
        + [("D", 1, d, float("nan")) for d in days[:3]]
    )
    served = {
        ("B", 0): 1,
        ("B", 1): 5,
        ("C", 0): 1,
        ("C", 1): 4,
        ("D", 0): 2,
        ("D", 1): 3,
    }
    by = reduce_stop_stats(
        stats, dates=days, split_directions=True, served_days=served
    ).set_index("stop_id")
    assert by.loc["B", "mean_headway"] == 10.0
    assert by.loc["B", "service_coverage"] == pytest.approx(0.2)
    assert by.loc["C", "service_coverage"] == pytest.approx(0.8)
    assert by.loc["D", "service_coverage"] == pytest.approx(0.6)
    # Without the days per direction it is the share it always was: any direction.
    old = reduce_stop_stats(stats, dates=days, split_directions=True)
    assert old.set_index("stop_id").loc["B", "service_coverage"] == pytest.approx(1.0)


def test_the_cached_records_keep_the_coverage_basis() -> None:
    record = _StopRecord(
        namespaced_stop_id="f:A",
        feed_id="f",
        raw_stop_id="A",
        geometry=sg.Point(-15.43, 28.1),
        headway_min=10.0,
        num_trips=10,
        route_types=[3],
        agency_ids=["A"],
        interpolated=False,
        service_coverage=None,
        coverage_basis_days=1,
        coverage_unmeasured=True,
    )
    back = _stop_record_from_json(_stop_record_to_json(record))
    assert (back.coverage_basis_days, back.coverage_unmeasured) == (1, True)
    older = _stop_record_to_json(record)
    del older["coverage_basis_days"], older["coverage_unmeasured"]
    assert _stop_record_from_json(older).coverage_basis_days is None
    assert _stop_record_from_json(older).coverage_unmeasured is False
