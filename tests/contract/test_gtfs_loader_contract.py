"""Tier 3 — GtfsLoader end-to-end against project_backend.

Builds a minimal valid GTFS feed in-memory (4 trips, 3 stops, one
weekday calendar entry), zips it, exercises GtfsLoader.derive()
end-to-end on both backends. Asserts headway computation and the
end-to-end feature shape — the actual gtfs-kit primitives are
exercised against real GTFS data here, not monkeypatched."""

from __future__ import annotations

import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
import shapely.wkb

from ghsci.loaders.builtins.gtfs import GtfsLoader, GtfsLoaderParams, GtfsNoStopsInArea
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.backends import ingestion_run, open_backend, open_project


@pytest.fixture
def project_backend(
    backend_kind: str, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b, project_id).backend, project_id


_STOPS = {"S1": "45.0000", "S2": "45.0010", "S3": "45.0020"}
_HEADER = "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"


def _quarter_hourly(
    hour: int, stop: str, first_trip: int = 1, sequence: int = 1
) -> str:
    """Four trips calling at ``stop`` at :00, :15, :30 and :45 of ``hour``."""
    return "".join(
        f"T{first_trip + i},{hour:02d}:{15 * i + sequence - 1:02d}:00,"
        f"{hour:02d}:{15 * i + sequence - 1:02d}:00,{stop},{sequence}\n"
        for i in range(4)
    )


def _write_gtfs_zip(
    zip_path: Path, *, stop_times: str, stops: tuple[str, ...] = ("S1",)
) -> Path:
    """A minimal valid feed: one bus route (route_type=3), trips T1-T8 in one
    direction, one weekday calendar entry over 2024."""
    files = {
        "agency.txt": (
            "agency_id,agency_name,agency_url,agency_timezone\n"
            "agency_1,Test Agency,https://example.com,UTC\n"
        ),
        "routes.txt": (
            "route_id,agency_id,route_short_name,route_long_name,route_type\n"
            "R1,agency_1,1,Test Bus Line 1,3\n"
        ),
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n"
        + "".join(f"{stop},Stop {stop},{_STOPS[stop]},12.5000\n" for stop in stops),
        "trips.txt": "route_id,service_id,trip_id,direction_id\n"
        + "".join(f"R1,WKDY,T{i},0\n" for i in range(1, 9)),
        "stop_times.txt": stop_times,
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\n"
            "WKDY,1,1,1,1,1,0,0,20240101,20241231\n"
        ),
    }
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return zip_path


def _am_peak_feed(zip_path: Path) -> Path:
    """4 trips at 07:00, 07:15, 07:30, 07:45, each S1->S2->S3 a minute apart: every
    stop has 4 trips and a 15-min mean headway in the AM peak (07:00-10:00)."""
    return _write_gtfs_zip(
        zip_path,
        stops=("S1", "S2", "S3"),
        stop_times=_HEADER
        + "".join(_quarter_hourly(7, f"S{n}", sequence=n) for n in (1, 2, 3)),
    )


def _seed_pt_stop_feature_type_and_source(backend: Any) -> tuple[Any, Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="pt_stop",
        name="Public Transport Stop",
        geometry_family="point",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="gtfs",
        provider="GTFS",
        storage_type="vector",
        integration_role="gtfs",
        loader="GtfsLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Test GTFS feed",
            "attribution": "Test",
            "license": "CC0-1.0",
            "citations": ["test"],
        },
    )
    return ftype, source


_AOI = sg.box(12.0, 44.5, 13.0, 45.5)
_AOI_WKB_HEX = shapely.wkb.dumps(_AOI).hex().upper()


def _make_region_upstream(backend: Any) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    region_ftype = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    region_source = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="x",
        storage_type="vector",
        integration_role="region",
        loader="RegionLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    [region_feature] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_ftype.id,
                type_slug="region",
                source_id=region_source.id,
                ingestion_run_id=ingestion_run(backend),
                geometry_wkb_hex=_AOI_WKB_HEX,
                source_record_ref="project_region",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=region_feature.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [region_feature]},
    )


def _make_ctx(
    *,
    project_id: ProjectId,
    source_id: DataSourceId,
    work_root: Path,
    feed_path: Path,
    feature_type_id: str,
    **overrides: Any,
) -> LoaderContext:
    params = GtfsLoaderParams(
        feature_type_id=feature_type_id,
        feed_paths=[str(feed_path)],
        # Use a Wednesday in the calendar window (2024-01-17).
        representative_date="20240117",
        **overrides,
    ).model_dump()
    return LoaderContext(
        project_id=project_id,
        source_id=source_id,
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=work_root / "raw",
        standardized_dir=work_root / "std",
        work_dir=work_root / "work",
        params=params,
        started_at=datetime.now(UTC),
    )


def _derive(
    backend: Any,
    project_id: ProjectId,
    work_root: Path,
    feed_path: Path,
    **overrides: Any,
) -> CuratedWriteBatch:
    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=work_root,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
        **overrides,
    )
    return GtfsLoader().derive(ctx, {"region": region_upstream})


# ---------------------------------------------------------------------
# End-to-end through gtfs-kit + project_backend.
# ---------------------------------------------------------------------


@pytest.mark.contract
def test_gtfs_loader_measures_every_stop_and_round_trips(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """One pt_stop feature per GTFS stop, each with its 4 in-window trips (codex M9
    review #2: the aggregation used to discard the column and report 0) and its
    15-min mean headway, stored and read back.

    NO frequency cutoff is recorded alongside the headway: the consumers gate on
    ``headway_min`` against their own, so the keys are asserted ABSENT."""
    backend, project_id = project_backend
    batch = _derive(
        backend, project_id, tmp_path, _am_peak_feed(tmp_path / "test_feed.zip")
    )
    backend.apply_curated_write_batch(batch)

    rows = backend.feature.list_current_features(feature_type_slug="pt_stop")
    for features in (batch.features, rows):
        assert sorted(f.attributes_json["stop_id"] for f in features) == [
            "S1",
            "S2",
            "S3",
        ]
        for feat in features:
            assert 14.0 <= feat.attributes_json["headway_min"] <= 16.0
            assert feat.attributes_json["num_trips"] == 4
            for key in ("threshold_class", "threshold_min", "passes_threshold"):
                assert key not in feat.attributes_json


@pytest.mark.contract
def test_removing_every_feed_retires_the_stops_an_earlier_run_ingested(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """With no GTFS feed left, ``GtfsLoader`` leaves the plan and nothing else
    writes or retires ``pt_stop``. The stops an earlier data preparation
    ingested used to stay current, so the PT indicators kept scheduling (the
    planner probes ``exists_current_feature_type``) and reused the results
    built from them (their key reads the type's generation). Provisioning the
    feed-less config retires the stops and moves that generation."""
    from ghsci.orchestration.resolver.apply_provisioning import provision_apply
    from ghsci.settings import DatasetMetadata, SourceSelection
    from ghsci.testing import make_project_config

    backend, project_id = project_backend
    feed_path = _am_peak_feed(tmp_path / "test_feed.zip")
    backend.apply_curated_write_batch(_derive(backend, project_id, tmp_path, feed_path))
    ingested = backend.feature.digest_current_features(feature_type_slug="pt_stop")

    feed = SourceSelection(
        loader="gtfs_loader",
        metadata=DatasetMetadata(
            title="Test GTFS feed",
            attribution="Test",
            license="CC0-1.0",
            citations=["test"],
        ),
        params={"source_path": str(feed_path)},
    )
    provision_apply(make_project_config(gtfs=[feed]), backend)
    assert backend.feature.exists_current_feature_type("pt_stop")
    assert (
        backend.feature.digest_current_features(feature_type_slug="pt_stop") == ingested
    )

    provision_apply(make_project_config(gtfs=[]), backend)
    assert not backend.feature.exists_current_feature_type("pt_stop")
    retired = backend.feature.digest_current_features(feature_type_slug="pt_stop")
    assert retired != ingested

    # Idempotent: a second feed-less provisioning finds nothing to retire.
    provision_apply(make_project_config(gtfs=[]), backend)
    assert (
        backend.feature.digest_current_features(feature_type_slug="pt_stop") == retired
    )


@pytest.mark.contract
def test_gtfs_loader_route_types_filter_that_keeps_no_service_is_refused(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Codex M9 review #1 (HIGH): the synthetic feed has only
    route_type=3 (Bus). Restricting to route_types=[1] (Subway
    only) leaves no service for any stop: refused by name rather than
    written as an empty pt_stop layer every transit indicator reads as 0 %,
    or as stops the operator explicitly excluded."""
    backend, project_id = project_backend
    feed_path = _am_peak_feed(tmp_path / "test_feed.zip")
    with pytest.raises(GtfsNoStopsInArea) as excinfo:
        _derive(backend, project_id, tmp_path, feed_path, route_types=[1])
    assert excinfo.value.error_code == "gtfs_no_stops_in_area"
    # The message names the filter, not only the days and hours (review e).
    assert "the modes it keeps (route_types)" in str(excinfo.value)


@pytest.mark.contract
def test_gtfs_loader_counts_only_in_window_service(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Codex M9 round-2 #1 (MEDIUM): the served-stop gate and ``num_trips`` use the
    in-window count (07:00-10:00), not gtfs-kit's all-day one. S1 has 4 trips in the
    window and 4 at midday: 4. S2 is served at midday only: not emitted."""
    backend, project_id = project_backend
    feed_path = _write_gtfs_zip(
        tmp_path / "mixed_window.zip",
        stops=("S1", "S2"),
        stop_times=_HEADER
        + _quarter_hourly(7, "S1")
        + _quarter_hourly(12, "S1", first_trip=5)
        + _quarter_hourly(12, "S2", first_trip=5, sequence=2),
    )
    [feat] = _derive(backend, project_id, tmp_path, feed_path).features
    assert feat.attributes_json["stop_id"] == "S1"
    assert feat.attributes_json["num_trips"] == 4


@pytest.mark.contract
@pytest.mark.parametrize("departure", ["blank", "no column"])
def test_gtfs_loader_reads_arrival_time_when_departure_is_missing(
    project_backend: tuple[Any, ProjectId], tmp_path: Path, departure: str
) -> None:
    """GTFS defines arrival_time and departure_time as fallbacks for each other. A
    feed with departure_time blank (codex M9 round-3 #1), or without the column
    (round-5 #1, a KeyError), keeps its stops, their trips AND their headway
    (round-4 #1): gtfs-kit's compute_stop_stats reads departure_time only, so the
    fallback must be applied before it."""
    backend, project_id = project_backend
    times = ["07:00:00", "07:15:00", "07:30:00", "07:45:00"]
    if departure == "blank":
        stop_times = _HEADER + "".join(
            f"T{i},{time},,S1,1\n" for i, time in enumerate(times, 1)
        )
    else:
        stop_times = "trip_id,arrival_time,stop_id,stop_sequence\n" + "".join(
            f"T{i},{time},S1,1\n" for i, time in enumerate(times, 1)
        )
    feed_path = _write_gtfs_zip(tmp_path / "arrival_only.zip", stop_times=stop_times)

    [feat] = _derive(backend, project_id, tmp_path, feed_path).features
    assert feat.attributes_json["stop_id"] == "S1"
    assert feat.attributes_json["num_trips"] == 4
    assert 14.0 <= feat.attributes_json["headway_min"] <= 16.0
