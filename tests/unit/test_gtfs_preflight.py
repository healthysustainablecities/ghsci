from __future__ import annotations

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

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


# ---- Preflight and the loader must agree on the analysed service days ----
#
# The preflight's whole promise (its module docstring) is: "can the configured feed be
# ingested by GtfsLoader for the chosen service day and time window?" A day constraint
# that only the LOADER enforces breaks that promise — the settings UI reports a green
# feed and apply then refuses it, and every date it suggests fails too. Both resolve the
# days through the shared `resolve_service_days`, and these lock that.


@pytest.mark.unit
def test_a_representative_date_outside_the_analysed_days_is_an_error(
    tmp_path: Path,
) -> None:
    """2024-01-17 is a Wednesday; `saturday_daytime` analyses Saturdays. The loader
    rejects this — so preflight must too, rather than green-lighting it."""
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(_request(feed, time_window="saturday_daytime"))

    assert result.status == "error"
    assert any("wednesday" in e and "saturday" in e for e in result.errors), (
        result.errors
    )


@pytest.mark.unit
def test_suggested_dates_are_only_dates_the_loader_will_accept(tmp_path: Path) -> None:
    """Suggesting a Wednesday for a Saturday analysis walks the user into a wall: they
    take the suggestion, and apply rejects it for the same reason."""
    from datetime import datetime

    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(_request(feed, time_window="saturday_daytime"))

    assert all(
        datetime.strptime(d, "%Y%m%d").weekday() == 5  # noqa: PLR2004
        for d in result.suggested_dates
    ), result.suggested_dates


@pytest.mark.unit
def test_explicit_service_days_override_the_window_in_preflight_too(
    tmp_path: Path,
) -> None:
    """`service_days` is on the request precisely so preflight resolves the SAME days the
    loader will. An explicit override must win here exactly as it does there."""
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    # A Wednesday date under a Saturday window: rejected by default (see the test
    # above), but the operator overrode the analysed days to include Wednesday — so the
    # DAY complaint must disappear. (The fixture still has no trips in
    # saturday_daytime's 09:00-18:00 band, which is a separate, legitimate error — this
    # asserts on the day check specifically, not on a clean bill of health.)
    without = preflight_gtfs_feed(_request(feed, time_window="saturday_daytime"))
    with_override = preflight_gtfs_feed(
        _request(feed, time_window="saturday_daytime", service_days=("wednesday",))
    )

    assert any("wednesday" in e and "saturday" in e for e in without.errors)
    assert not any("is a wednesday" in e for e in with_override.errors), (
        with_override.errors
    )


@pytest.mark.unit
def test_preflight_accepts_an_explicit_time_band(tmp_path: Path) -> None:
    """The whole point of opening the vocabulary: a band TCQSM does not name must work
    through the preflight path too, not just the loader."""
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(
        _request(feed, time_window={"start": "06:30:00", "end": "20:00:00"})
    )

    assert result.status == "ok", result.errors
    assert result.summary.in_window_trip_count > 0


@pytest.mark.unit
def test_a_date_range_outside_the_feeds_calendar_is_an_error(tmp_path: Path) -> None:
    """The headway is averaged over EVERY analysis date, not just representative_date. A
    range landing outside the feed's calendar yields dates with no active service: every
    stop gets a null headway and the apply emits ZERO pt_stops — the public-transport
    layer silently vanishes while preflight reports the feed as fine.

    The loader cannot catch this (it cannot tell "wrong dates" from "no transit here"),
    so the preflight must."""
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(
        _request(
            feed, date_range=("20990101", "20990201")
        )  # long after the fixture ends
    )

    assert result.status == "error"
    assert any("No GTFS service runs on ANY date" in e for e in result.errors), (
        result.errors
    )


@pytest.mark.unit
def test_a_date_range_inside_the_feeds_calendar_is_accepted(tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(_request(feed, date_range=("20240115", "20240120")))

    assert not any("No GTFS service runs" in e for e in result.errors), result.errors


@pytest.mark.unit
def test_feed_times_the_headway_engine_cannot_read_are_reported(tmp_path: Path) -> None:
    """The gate parses feed times with pandas; the engine uses gtfs-kit's stricter
    int(HH):int(MM):int(SS). A row like "0730" is admitted by one and dropped by the
    other, so a stop served only by such trips is emitted with a NULL headway and reads
    as "no frequent service" — silently.

    We keep the stop (it exists; its frequency is genuinely unknown), but the operator
    must be TOLD. Silence is the defect, not the retention."""
    feed = tmp_path / "feed.zip"
    _write_gtfs(
        feed,
        {
            "stop_times.txt": (
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                # "0730" has no colons: pandas parses it, gtfs-kit does not.
                "t1,0730,0730,s1,1\n"
                "t1,08:00:00,08:00:00,s1,2\n"
            )
        },
    )

    result = preflight_gtfs_feed(_request(feed))

    assert any("headway engine cannot read" in w for w in result.warnings), (
        result.warnings
    )


# ---------------------------------------------------------------------
# The preflight must report the methodology the LOADER will actually use.
# ---------------------------------------------------------------------


def test_partially_populated_direction_id_reports_the_split_as_unusable(
    tmp_path: Path,
) -> None:
    """A feed where SOME active trips carry ``direction_id`` and some do not.

    The loader requires EVERY active trip to carry one (``direction_ids_complete``),
    because gtfs-kit DISCARDS null-direction trips when splitting — so a partial feed
    would lose every trip on the routes that left the field blank, and the stops served
    only by those. The loader therefore downgrades to pooled headways.

    The preflight used to accept ANY non-blank value, so it rendered "Direction split:
    Available" for exactly this feed while the run silently pooled. A preflight that
    reports a methodology the apply does not use is worse than no preflight — and it is
    the drift class ``_gtfs_calendar`` exists to prevent."""
    feed = tmp_path / "feed.zip"
    _write_gtfs(
        feed,
        {
            "trips.txt": (
                "route_id,service_id,trip_id,direction_id\n"
                "r1,wk,t1,0\n"
                "r1,wk,t2,\n"  # blank — routine on merged feeds / loop routes
            )
        },
    )

    result = preflight_gtfs_feed(_request(feed))

    assert result.summary.direction_split_usable is False
    assert any("direction_id" in w for w in result.warnings), result.warnings


def test_fully_populated_direction_id_still_reports_the_split_as_usable(
    tmp_path: Path,
) -> None:
    """The other side of the rule — the base fixture populates every trip."""
    feed = tmp_path / "feed.zip"
    _write_gtfs(feed)

    result = preflight_gtfs_feed(_request(feed))

    assert result.summary.direction_split_usable is True
    assert not any("direction_id" in w for w in result.warnings), result.warnings


def test_suggested_dates_from_calendar_dates_respect_the_service_days(
    tmp_path: Path,
) -> None:
    """``calendar_dates.txt`` alone is a valid feed, and its suggestions were UNFILTERED.

    A Saturday analysis of such a feed got a list of weekdays — which
    ``GtfsLoaderParams._representative_date_is_a_service_day`` then rejects. The preflight
    was handing the user dates guaranteed to fail, which is the exact loop ``service_days``
    was added to break. (The ``calendar.txt`` branch already filtered; only this one did
    not, so the bug needed a calendar-less feed to surface.)

    2024-01-15..19 are Mon–Fri; 2024-01-20 is a Saturday."""
    feed = tmp_path / "feed.zip"
    _write_gtfs(
        feed,
        {
            "calendar.txt": None,  # calendar_dates-only feed
            "calendar_dates.txt": (
                "service_id,date,exception_type\n"
                "wk,20240115,1\n"  # Monday
                "wk,20240116,1\n"  # Tuesday
                "wk,20240120,1\n"  # SATURDAY
            ),
        },
    )

    # A Saturday analysis, with a weekday representative_date -> rejected, and the
    # suggestions offered must all be Saturdays.
    result = preflight_gtfs_feed(
        _request(feed, representative_date="20240117", time_window="saturday_daytime")
    )

    assert result.status == "error"
    assert result.suggested_dates == ["20240120"], result.suggested_dates


def test_a_zip_bomb_is_an_error_not_a_read(tmp_path: Path) -> None:
    bomb = tmp_path / "bomb.zip"
    _write_gtfs(bomb)
    with ZipFile(bomb, "a", ZIP_DEFLATED) as zf:
        zf.writestr("shapes.txt", b"0" * 4 * 2**20)

    result = preflight_gtfs_feed(_request(bomb))

    assert result.status == "error"
    assert "expands more than" in result.errors[0]


def test_errors_never_show_server_paths(tmp_path: Path) -> None:
    missing = preflight_gtfs_feed(_request(tmp_path / "gone.zip"))
    not_zip = tmp_path / "feed.zip"
    not_zip.write_text("not a zip")
    broken = preflight_gtfs_feed(_request(not_zip))

    for result in (missing, broken):
        assert result.status == "error"
        assert str(tmp_path) not in " ".join(result.errors)
