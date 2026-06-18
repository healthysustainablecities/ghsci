from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

import pytest

from ghsci.loaders.builtins._gtfs_preflight import (
    GtfsPreflightRequest,
    preflight_gtfs_feed,
)

pytestmark = pytest.mark.unit


def _write_gtfs(path: Path, overrides: dict[str, str | None] | None = None) -> None:
    files = {
        "agency.txt": (
            "agency_id,agency_name,agency_url,agency_timezone\n"
            "a,Transit Agency,https://example.test,Europe/Rome\n"
        ),
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\ns1,Main,45.0,7.0\n",
        "routes.txt": "route_id,agency_id,route_short_name,route_type\nr1,a,1,3\n",
        "trips.txt": "route_id,service_id,trip_id,direction_id\nr1,wk,t1,0\nr1,wk,t2,1\n",
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            "t1,07:00:00,07:00:00,s1,1\n"
            "t2,07:20:00,07:20:00,s1,1\n"
        ),
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
            "wk,1,1,1,1,1,0,0,20240101,20241231\n"
        ),
        "feed_info.txt": (
            "feed_publisher_name,feed_publisher_url,feed_lang\n"
            "Example Feed,https://example.test,en\n"
        ),
    }
    files.update(overrides or {})
    with ZipFile(path, "w") as zf:
        for name, text in files.items():
            if text is not None:
                zf.writestr(name, text)


def _request(path: Path, **overrides: object) -> GtfsPreflightRequest:
    params = {"representative_date": "20240117", **overrides}
    return GtfsPreflightRequest(
        source_path=str(path),
        **params,
    )


def test_valid_feed_is_ok(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(_request(feed))

    assert result.status == "ok"
    assert result.errors == []
    assert result.summary.active_service_count == 1
    assert result.summary.in_window_trip_count == 2
    assert result.summary.served_stop_count == 1
    assert result.summary.direction_split_usable is True


def test_impossible_representative_date_is_error(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(_request(feed, representative_date="20240231"))

    assert result.status == "error"
    assert any("real calendar date" in e for e in result.errors)


def test_missing_required_file_is_error(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed, {"stops.txt": None})

    result = preflight_gtfs_feed(_request(feed))

    assert result.status == "error"
    assert any("Missing required GTFS file: stops.txt" in e for e in result.errors)


def test_missing_required_column_is_error(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed, {"trips.txt": "route_id,service_id\nr1,wk\n"})

    result = preflight_gtfs_feed(_request(feed))

    assert result.status == "error"
    assert any(
        "trips.txt is missing required column: trip_id" in e for e in result.errors
    )


def test_blank_ingestion_critical_value_is_error(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(
        feed, {"stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n,Main,45.0,7.0\n"}
    )

    result = preflight_gtfs_feed(_request(feed))

    assert result.status == "error"
    assert any(
        "blank values in ingestion-critical column stop_id" in e for e in result.errors
    )


def test_broken_references_are_errors(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(
        feed,
        {
            "stop_times.txt": "trip_id,departure_time,stop_id,stop_sequence\nbad,07:00:00,s1,1\n"
        },
    )

    result = preflight_gtfs_feed(_request(feed))

    assert result.status == "error"
    assert any("unknown trip_id" in e for e in result.errors)


def test_no_service_on_date_is_error_with_suggestions(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(_request(feed, representative_date="20250117"))

    assert result.status == "error"
    assert any("No GTFS services are active" in e for e in result.errors)
    assert result.suggested_dates


def test_no_in_window_trips_is_error(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(
        feed,
        {
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t1,12:00:00,12:00:00,s1,1\n"
            )
        },
    )

    result = preflight_gtfs_feed(_request(feed))

    assert result.status == "error"
    assert any("No trips run inside" in e for e in result.errors)


def test_in_window_trips_only_at_unusable_stops_is_error(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(
        feed, {"stops.txt": "stop_id,stop_name,stop_lat,stop_lon\ns1,Main,999,7.0\n"}
    )

    result = preflight_gtfs_feed(_request(feed))

    assert result.status == "error"
    assert any("usable WGS84 coordinates" in e for e in result.errors)


def test_valid_feed_outside_aoi_is_error_with_aoi_counts(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(_request(feed, bbox=(-1.0, 50.0, 0.0, 51.0)))

    assert result.status == "error"
    assert any("inside the project area" in e for e in result.errors)
    assert result.summary.usable_stop_count_in_aoi == 0
    assert result.summary.served_stop_count == 1
    assert result.summary.served_stop_count_in_aoi == 0
    assert result.summary.in_window_trip_count_in_aoi == 0


def test_valid_feed_inside_aoi_passes_with_aoi_counts(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(_request(feed, bbox=(6.9, 44.9, 7.1, 45.1)))

    assert result.status == "ok"
    assert result.summary.usable_stop_count_in_aoi == 1
    assert result.summary.served_stop_count_in_aoi == 1
    assert result.summary.in_window_trip_count_in_aoi == 2


def test_missing_direction_id_is_warning(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(
        feed,
        {
            "trips.txt": "route_id,service_id,trip_id\nr1,wk,t1\n",
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t1,07:00:00,07:00:00,s1,1\n"
            ),
        },
    )

    result = preflight_gtfs_feed(_request(feed))

    assert result.status == "warning"
    assert any("direction_id" in w for w in result.warnings)
    assert result.summary.direction_split_usable is False


def test_missing_stop_times_values_warns_about_interpolation(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(
        feed,
        {
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "t1,07:00:00,07:00:00,s1,1\n"
                "t2,,,s1,1\n"
            )
        },
    )

    result = preflight_gtfs_feed(_request(feed))

    assert result.status == "warning"
    assert any("neither arrival_time nor departure_time" in w for w in result.warnings)
