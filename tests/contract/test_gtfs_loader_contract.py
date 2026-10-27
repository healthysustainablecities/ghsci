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


def _build_minimal_gtfs_zip(zip_path: Path) -> None:
    """Synthesize a minimal valid GTFS feed:
    - 1 agency, 1 route (route_type=3 = Bus)
    - 3 stops along a line at lat=45.0
    - 4 trips at 07:00, 07:15, 07:30, 07:45 (15-min headway in the
      AM peak window 07:00-10:00)
    - calendar.txt has one weekday entry covering 2024-01-15..2024-01-21

    Mean headway across the 4 stops within the 07:00-10:00 window:
    each stop has 4 trips, 3 inter-arrival gaps = 15 min each,
    so mean_headway should be 15.0 min."""
    files: dict[str, str] = {}

    files["agency.txt"] = (
        "agency_id,agency_name,agency_url,agency_timezone\n"
        "agency_1,Test Agency,https://example.com,UTC\n"
    )
    files["routes.txt"] = (
        "route_id,agency_id,route_short_name,route_long_name,route_type\n"
        "R1,agency_1,1,Test Bus Line 1,3\n"
    )
    files["stops.txt"] = (
        "stop_id,stop_name,stop_lat,stop_lon\n"
        "S1,First Stop,45.0000,12.5000\n"
        "S2,Second Stop,45.0010,12.5000\n"
        "S3,Third Stop,45.0020,12.5000\n"
    )
    files["trips.txt"] = (
        "route_id,service_id,trip_id,direction_id\n"
        "R1,WKDY,T1,0\n"
        "R1,WKDY,T2,0\n"
        "R1,WKDY,T3,0\n"
        "R1,WKDY,T4,0\n"
    )
    # 4 trips, each visiting S1->S2->S3 with 1-min between stops.
    # Departure times at S1: 07:00, 07:15, 07:30, 07:45.
    files["stop_times.txt"] = (
        "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        "T1,07:00:00,07:00:00,S1,1\n"
        "T1,07:01:00,07:01:00,S2,2\n"
        "T1,07:02:00,07:02:00,S3,3\n"
        "T2,07:15:00,07:15:00,S1,1\n"
        "T2,07:16:00,07:16:00,S2,2\n"
        "T2,07:17:00,07:17:00,S3,3\n"
        "T3,07:30:00,07:30:00,S1,1\n"
        "T3,07:31:00,07:31:00,S2,2\n"
        "T3,07:32:00,07:32:00,S3,3\n"
        "T4,07:45:00,07:45:00,S1,1\n"
        "T4,07:46:00,07:46:00,S2,2\n"
        "T4,07:47:00,07:47:00,S3,3\n"
    )
    files["calendar.txt"] = (
        "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
        "start_date,end_date\n"
        "WKDY,1,1,1,1,1,0,0,20240101,20241231\n"
    )

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)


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


# ---------------------------------------------------------------------
# End-to-end through gtfs-kit + project_backend.
# ---------------------------------------------------------------------


@pytest.mark.contract
def test_gtfs_loader_emits_one_pt_stop_feature_per_gtfs_stop(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The synthetic feed has 3 stops; the loader must emit 3
    pt_stop features (one per GTFS stop)."""
    backend, project_id = project_backend
    feed_path = tmp_path / "test_feed.zip"
    _build_minimal_gtfs_zip(feed_path)

    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
    )

    batch = GtfsLoader().derive(ctx, {"region": region_upstream})

    assert len(batch.features) == 3
    stop_ids = {f.attributes_json["stop_id"] for f in batch.features}
    assert stop_ids == {"S1", "S2", "S3"}


@pytest.mark.contract
def test_gtfs_loader_computes_15_minute_mean_headway(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The synthetic feed has 4 trips at 15-min spacing in the AM
    peak — so each stop's mean_headway should be 15.0 min."""
    backend, project_id = project_backend
    feed_path = tmp_path / "test_feed.zip"
    _build_minimal_gtfs_zip(feed_path)
    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
    )
    batch = GtfsLoader().derive(ctx, {"region": region_upstream})

    for feat in batch.features:
        hw = feat.attributes_json["headway_min"]
        assert hw is not None
        assert 14.0 <= hw <= 16.0, (
            f"stop {feat.attributes_json['stop_id']} headway {hw} min, expected ~15"
        )


@pytest.mark.contract
def test_gtfs_loader_records_the_measured_headway_and_no_cutoff(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """A 15-min mean headway lands in ``headway_min`` as the datum, and NO frequency
    cutoff is recorded alongside it.

    The loader used to stamp ``passes_threshold`` against a configured ``threshold_class``.
    That drove no indicator — ``sp_distance_pt_stop_headway_le_{20,30}_m`` gate on
    ``headway_min`` against their own slug-encoded cutoff — so it was a viz choice frozen
    into the stored data. The keys are asserted ABSENT so it cannot creep back."""
    backend, project_id = project_backend
    feed_path = tmp_path / "test_feed.zip"
    _build_minimal_gtfs_zip(feed_path)
    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
    )
    batch = GtfsLoader().derive(ctx, {"region": region_upstream})
    assert batch.features
    for feat in batch.features:
        assert 14.0 <= feat.attributes_json["headway_min"] <= 16.0
        for key in ("threshold_class", "threshold_min", "passes_threshold"):
            assert key not in feat.attributes_json


@pytest.mark.contract
def test_gtfs_loader_round_trips_features_through_backend(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """End-to-end through bulk_insert_features → list_current_features."""
    backend, project_id = project_backend
    feed_path = tmp_path / "test_feed.zip"
    _build_minimal_gtfs_zip(feed_path)
    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
    )
    batch = GtfsLoader().derive(ctx, {"region": region_upstream})
    backend.apply_curated_write_batch(batch)

    rows = backend.feature.list_current_features(feature_type_slug="pt_stop")
    assert len(rows) == 3
    headways = sorted(r.attributes_json["headway_min"] for r in rows)
    assert all(14.0 <= h <= 16.0 for h in headways)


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
    feed_path = tmp_path / "test_feed.zip"
    _build_minimal_gtfs_zip(feed_path)
    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
    )
    backend.apply_curated_write_batch(
        GtfsLoader().derive(ctx, {"region": region_upstream})
    )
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
def test_gtfs_loader_legacy_v0_parity_via_one_param_override(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Honest legacy-replication contract: GHSCI v0 paper parity is
    ``legacy_no_direction_split=True``. No YAML overlay file.

    It used to read "two overrides", the other being ``threshold_class=frequent_30``. That
    one was never load-bearing: v0's 30-minute class IS the
    ``pct_access_500m_pt_gtfs_freq_30_score`` grid indicator, computed from routing, needing no loader
    knob to exist."""
    backend, project_id = project_backend
    feed_path = tmp_path / "test_feed.zip"
    _build_minimal_gtfs_zip(feed_path)
    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
        legacy_no_direction_split=True,
    )
    batch = GtfsLoader().derive(ctx, {"region": region_upstream})
    assert batch.features
    for feat in batch.features:
        assert feat.attributes_json["split_directions"] is False


@pytest.mark.contract
def test_gtfs_loader_route_types_filter_that_keeps_no_service_is_refused(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Codex M9 review #1 (HIGH): the synthetic feed has only
    route_type=3 (Bus). Restricting to route_types=[1] (Subway
    only) leaves no service for any stop; the loader MUST NOT write a
    pt_stop layer rather than emitting every stop with
    headway_min=None — otherwise consumers that treat
    feature_type='pt_stop' as the inventory of public-transport
    stops will count stops the operator explicitly excluded."""
    backend, project_id = project_backend
    feed_path = tmp_path / "test_feed.zip"
    _build_minimal_gtfs_zip(feed_path)
    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
        route_types=[1],  # Subway only — feed has Bus only.
    )
    # No stop keeps service, so the layer would be empty: refused by name rather
    # than written as an empty pt_stop layer every transit indicator reads as 0 %.
    with pytest.raises(GtfsNoStopsInArea) as excinfo:
        GtfsLoader().derive(ctx, {"region": region_upstream})
    assert excinfo.value.error_code == "gtfs_no_stops_in_area"
    # The message names the filter, not only the days and hours (review e).
    assert "the modes it keeps (route_types)" in str(excinfo.value)


@pytest.mark.contract
def test_gtfs_loader_emits_num_trips_greater_than_zero_for_real_service(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Codex M9 review #2 (MEDIUM): the synthetic feed has 4 trips
    visiting each stop in the AM peak window, so num_trips MUST
    appear as 4 in attributes_json (or 8 with split_directions on a
    bidirectional feed; this fixture is single-direction so it's 4).
    Prior version always reported 0 because the stats aggregation
    discarded the column."""
    backend, project_id = project_backend
    feed_path = tmp_path / "test_feed.zip"
    _build_minimal_gtfs_zip(feed_path)
    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
    )
    batch = GtfsLoader().derive(ctx, {"region": region_upstream})
    assert len(batch.features) == 3
    for feat in batch.features:
        nt = feat.attributes_json["num_trips"]
        assert nt > 0, (
            f"stop {feat.attributes_json['stop_id']} reports "
            f"num_trips={nt}; gtfs-kit's stats showed real trips so "
            "the aggregation must preserve the column."
        )
        # The fixture has exactly 4 trips per stop in-window
        # (single direction → split-directions sum is just 4).
        assert nt == 4


def _build_midday_only_gtfs_zip(zip_path: Path) -> None:
    """Variant of the synthetic feed where ALL trips run at midday
    (12:00, 12:15, 12:30, 12:45) — entirely OUTSIDE the AM peak
    window 07:00–10:00. Used to verify the served_stops gate uses
    the IN-WINDOW count, not gtfs-kit's all-day num_trips."""
    files: dict[str, str] = {}
    files["agency.txt"] = (
        "agency_id,agency_name,agency_url,agency_timezone\n"
        "agency_1,Test Agency,https://example.com,UTC\n"
    )
    files["routes.txt"] = (
        "route_id,agency_id,route_short_name,route_long_name,route_type\n"
        "R1,agency_1,1,Test Bus Line 1,3\n"
    )
    files["stops.txt"] = (
        "stop_id,stop_name,stop_lat,stop_lon\nS1,First Stop,45.0000,12.5000\n"
    )
    files["trips.txt"] = (
        "route_id,service_id,trip_id,direction_id\n"
        "R1,WKDY,T1,0\n"
        "R1,WKDY,T2,0\n"
        "R1,WKDY,T3,0\n"
        "R1,WKDY,T4,0\n"
    )
    # All trips at midday, OUTSIDE the AM-peak window.
    files["stop_times.txt"] = (
        "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        "T1,12:00:00,12:00:00,S1,1\n"
        "T2,12:15:00,12:15:00,S1,1\n"
        "T3,12:30:00,12:30:00,S1,1\n"
        "T4,12:45:00,12:45:00,S1,1\n"
    )
    files["calendar.txt"] = (
        "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
        "start_date,end_date\n"
        "WKDY,1,1,1,1,1,0,0,20240101,20241231\n"
    )
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)


@pytest.mark.contract
def test_gtfs_loader_excludes_stops_with_only_out_of_window_service(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Codex M9 round-2 #1 (MEDIUM): a stop served ONLY at midday
    (12:00–12:45) must NOT pass the served_stops gate when the
    operator's window is weekday_am_peak (07:00–10:00). gtfs-kit's
    all-day num_trips would say 4 here; the in-window count is 0,
    so no stop is emitted and the empty layer is refused."""
    backend, project_id = project_backend
    feed_path = tmp_path / "midday_only.zip"
    _build_midday_only_gtfs_zip(feed_path)
    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
    )
    # The gate keeps no stop, so the layer is refused rather than written empty.
    with pytest.raises(GtfsNoStopsInArea):
        GtfsLoader().derive(ctx, {"region": region_upstream})


@pytest.mark.contract
def test_gtfs_loader_num_trips_reflects_in_window_count_only(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The synthetic 4-in-window feed reports num_trips=4. If we
    extend it with out-of-window trips, num_trips should STILL be
    4 — the emitted attribute is the in-window count, not all-day."""
    backend, project_id = project_backend
    feed_path = tmp_path / "mixed_window.zip"
    # 4 trips in-window (07:00..07:45) + 4 trips out-of-window
    # (12:00..12:45). All-day num_trips would be 8; in-window is 4.
    files = {
        "agency.txt": (
            "agency_id,agency_name,agency_url,agency_timezone\n"
            "agency_1,Test Agency,https://example.com,UTC\n"
        ),
        "routes.txt": (
            "route_id,agency_id,route_short_name,route_long_name,route_type\n"
            "R1,agency_1,1,Test Bus,3\n"
        ),
        "stops.txt": (
            "stop_id,stop_name,stop_lat,stop_lon\nS1,First Stop,45.0000,12.5000\n"
        ),
        "trips.txt": (
            "route_id,service_id,trip_id,direction_id\n"
            "R1,WKDY,T1,0\nR1,WKDY,T2,0\nR1,WKDY,T3,0\nR1,WKDY,T4,0\n"
            "R1,WKDY,T5,0\nR1,WKDY,T6,0\nR1,WKDY,T7,0\nR1,WKDY,T8,0\n"
        ),
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            # In-window:
            "T1,07:00:00,07:00:00,S1,1\n"
            "T2,07:15:00,07:15:00,S1,1\n"
            "T3,07:30:00,07:30:00,S1,1\n"
            "T4,07:45:00,07:45:00,S1,1\n"
            # Out-of-window:
            "T5,12:00:00,12:00:00,S1,1\n"
            "T6,12:15:00,12:15:00,S1,1\n"
            "T7,12:30:00,12:30:00,S1,1\n"
            "T8,12:45:00,12:45:00,S1,1\n"
        ),
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\n"
            "WKDY,1,1,1,1,1,0,0,20240101,20241231\n"
        ),
    }
    with zipfile.ZipFile(feed_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)

    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
    )
    [feat] = GtfsLoader().derive(ctx, {"region": region_upstream}).features
    # 4 in-window trips, NOT 8 all-day.
    assert feat.attributes_json["num_trips"] == 4, (
        f"num_trips={feat.attributes_json['num_trips']} on a 4-in-window "
        f"+ 4-out-of-window fixture; must be the in-window count, not "
        "all-day."
    )


@pytest.mark.contract
def test_gtfs_loader_uses_arrival_time_fallback_when_departure_blank(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Codex M9 round-3 #1 (MEDIUM): GTFS spec defines arrival_time
    and departure_time as equivalent fallbacks for each other when
    one is missing. The in-window gate must respect that — a feed
    that populates arrival_time but leaves departure_time blank
    must NOT be silently excluded from the served_stops set.

    Synthetic fixture: 4 trips with arrival_time in 07:00-07:45
    range but DEPARTURE_TIME blank (allowed per spec; rare but
    real)."""
    backend, project_id = project_backend
    feed_path = tmp_path / "arrival_only.zip"
    files = {
        "agency.txt": (
            "agency_id,agency_name,agency_url,agency_timezone\n"
            "agency_1,Test Agency,https://example.com,UTC\n"
        ),
        "routes.txt": (
            "route_id,agency_id,route_short_name,route_long_name,route_type\n"
            "R1,agency_1,1,Test Bus,3\n"
        ),
        "stops.txt": (
            "stop_id,stop_name,stop_lat,stop_lon\nS1,First Stop,45.0000,12.5000\n"
        ),
        "trips.txt": (
            "route_id,service_id,trip_id,direction_id\n"
            "R1,WKDY,T1,0\nR1,WKDY,T2,0\nR1,WKDY,T3,0\nR1,WKDY,T4,0\n"
        ),
        # arrival_time populated, departure_time blank — legal GTFS.
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            "T1,07:00:00,,S1,1\n"
            "T2,07:15:00,,S1,1\n"
            "T3,07:30:00,,S1,1\n"
            "T4,07:45:00,,S1,1\n"
        ),
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\n"
            "WKDY,1,1,1,1,1,0,0,20240101,20241231\n"
        ),
    }
    with zipfile.ZipFile(feed_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)

    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
    )
    batch = GtfsLoader().derive(ctx, {"region": region_upstream})

    # MUST emit one feature for S1 — the arrival_time fallback
    # makes those 4 trips count as in-window.
    assert len(batch.features) == 1, (
        f"feed with arrival_time-only stop_times produced "
        f"{len(batch.features)} features; expected 1 (the spec-"
        "mandated arrival↔departure fallback was ignored)"
    )
    [feat] = batch.features
    assert feat.attributes_json["stop_id"] == "S1"
    assert feat.attributes_json["num_trips"] == 4
    # Codex M9 round-4 #1: the fallback must also populate
    # headway_min (gtfs-kit's compute_stop_stats only looks at
    # departure_time, so without normalization the stop would
    # appear as num_trips=4 / headway_min=None — frequent service
    # silently recorded as having no measurable headway, which the
    # headway_le indicator gates then read as "not frequent").
    assert feat.attributes_json["headway_min"] is not None, (
        "arrival-only fixture produced num_trips=4 but "
        "headway_min=None; the spec fallback must be applied to "
        "feed.stop_times BEFORE compute_stop_stats so gtfs-kit "
        "sees the in-window service."
    )
    # 4 trips at 15-min spacing → ~15 min mean headway.
    assert 14.0 <= feat.attributes_json["headway_min"] <= 16.0


@pytest.mark.contract
def test_gtfs_loader_handles_missing_departure_time_column(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Codex M9 round-5 #1 (MEDIUM): real-world feeds sometimes
    omit one of the optional time columns entirely (schema drift
    on older / hand-curated feeds). The loader must NOT crash
    with KeyError — degrade gracefully by mirroring the present
    column into the missing one."""
    backend, project_id = project_backend
    feed_path = tmp_path / "no_departure_col.zip"
    files = {
        "agency.txt": (
            "agency_id,agency_name,agency_url,agency_timezone\n"
            "agency_1,Test Agency,https://example.com,UTC\n"
        ),
        "routes.txt": (
            "route_id,agency_id,route_short_name,route_long_name,route_type\n"
            "R1,agency_1,1,Test Bus,3\n"
        ),
        "stops.txt": (
            "stop_id,stop_name,stop_lat,stop_lon\nS1,First Stop,45.0000,12.5000\n"
        ),
        "trips.txt": (
            "route_id,service_id,trip_id,direction_id\n"
            "R1,WKDY,T1,0\nR1,WKDY,T2,0\nR1,WKDY,T3,0\nR1,WKDY,T4,0\n"
        ),
        # NO departure_time column at all — only arrival_time.
        "stop_times.txt": (
            "trip_id,arrival_time,stop_id,stop_sequence\n"
            "T1,07:00:00,S1,1\n"
            "T2,07:15:00,S1,1\n"
            "T3,07:30:00,S1,1\n"
            "T4,07:45:00,S1,1\n"
        ),
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\n"
            "WKDY,1,1,1,1,1,0,0,20240101,20241231\n"
        ),
    }
    with zipfile.ZipFile(feed_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)

    region_upstream = _make_region_upstream(backend)
    ftype, source = _seed_pt_stop_feature_type_and_source(backend)
    ctx = _make_ctx(
        project_id=project_id,
        source_id=source.id,
        work_root=tmp_path,
        feed_path=feed_path,
        feature_type_id=str(ftype.id),
    )
    # Must not raise KeyError. The loader mirrors arrival_time
    # into a synthesized departure_time column and proceeds.
    batch = GtfsLoader().derive(ctx, {"region": region_upstream})
    assert len(batch.features) == 1
    [feat] = batch.features
    assert feat.attributes_json["headway_min"] is not None
    assert feat.attributes_json["num_trips"] == 4
