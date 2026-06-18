"""Native Python GTFS preflight checks for the settings UI.

This module deliberately does *not* claim to be a complete GTFS validator.
MobilityData's canonical validator is Java-based, and GHSCI does not require a
JRE. The checks here are narrower: can the configured feed be ingested by
``GtfsLoader`` for the chosen service day and time window?
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal
from zipfile import BadZipFile, ZipFile

import pandas as pd
from pydantic import BaseModel, ConfigDict

from ghsci.loaders.taxonomies.gtfs_vocab import (
    RouteType,
    TCQSMTimeWindow,
    time_window_to_hhmm,
)

PreflightStatus = Literal["ok", "warning", "error"]
BBox = tuple[float, float, float, float]

_REQUIRED_COLUMNS: dict[str, set[str]] = {
    "agency.txt": {"agency_name", "agency_url", "agency_timezone"},
    "stops.txt": {"stop_id", "stop_lat", "stop_lon"},
    "routes.txt": {"route_id", "route_type"},
    "trips.txt": {"route_id", "service_id", "trip_id"},
    "stop_times.txt": {"trip_id", "stop_id", "stop_sequence"},
}
_REQUIRED_FILES = set(_REQUIRED_COLUMNS)


class GtfsPreflightRequest(BaseModel):
    """One preflight target.

    The API route accepts the same shape, and service-fetch targets are resolved
    to ``source_path`` before calling ``preflight_gtfs_feed``.
    """

    model_config = ConfigDict(extra="forbid")

    source_path: str
    representative_date: str
    time_window: TCQSMTimeWindow = "weekday_am_peak"
    route_types: list[RouteType] | None = None
    agency_ids: list[str] | None = None
    interpolate_stop_times: bool = False
    bbox: BBox | None = None


class GtfsPreflightSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feed_title: str | None = None
    agency_names: list[str] = []
    service_start_date: str | None = None
    service_end_date: str | None = None
    active_service_count: int = 0
    active_trip_count: int = 0
    in_window_trip_count: int = 0
    stop_count: int = 0
    usable_stop_count: int = 0
    usable_stop_count_in_aoi: int = 0
    served_stop_count: int = 0
    served_stop_count_in_aoi: int = 0
    in_window_trip_count_in_aoi: int = 0
    route_types: list[int] = []
    agencies: list[str] = []
    direction_split_usable: bool = False


class GtfsPreflightResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: PreflightStatus
    errors: list[str] = []
    warnings: list[str] = []
    suggested_dates: list[str] = []
    summary: GtfsPreflightSummary = GtfsPreflightSummary()


def preflight_gtfs_feed(request: GtfsPreflightRequest) -> GtfsPreflightResult:
    """Inspect a GTFS zip for GHSCI ingestion readiness."""

    errors: list[str] = []
    warnings: list[str] = []
    path = Path(request.source_path)
    if _parse_representative_date(request.representative_date) is None:
        return _result(
            errors=["representative_date must be YYYYMMDD and a real calendar date."],
            warnings=[],
            suggested_dates=[],
        )
    if not path.exists():
        return _result(errors=[f"GTFS feed not found: {path}"], warnings=warnings)

    try:
        tables = _read_tables(path, errors)
    except BadZipFile:
        return _result(
            errors=[f"GTFS feed is not a readable zip: {path}"], warnings=warnings
        )
    if errors:
        return _result(errors=errors, warnings=warnings)

    _validate_required_columns(tables, errors)
    if not errors:
        _validate_nonblank_values(tables, errors)
    if errors:
        return _result(
            errors=errors,
            warnings=warnings,
            suggested_dates=_suggest_dates(tables),
            summary=_summary(tables),
        )
    _validate_references(tables, errors)
    if errors:
        return _result(
            errors=errors,
            warnings=warnings,
            suggested_dates=_suggest_dates(tables),
            summary=_summary(tables),
        )

    trips = tables["trips.txt"].copy()
    routes = tables["routes.txt"].copy()
    stop_times = tables["stop_times.txt"].copy()
    stops = tables["stops.txt"].copy()

    agency_names = _agency_names(tables)
    if not agency_names:
        warnings.append("agency.txt has no agency_name values.")
    if "feed_info.txt" not in tables:
        warnings.append(
            "feed_info.txt is missing; feed version/date provenance is limited."
        )

    trips = _apply_trip_filters(trips, routes, request, errors, warnings)
    if errors:
        return _result(
            errors=errors,
            warnings=warnings,
            suggested_dates=_suggest_dates(tables),
            summary=_summary(tables, trips=trips),
        )

    active_services = _active_services(tables, request.representative_date)
    if not active_services:
        errors.append(f"No GTFS services are active on {request.representative_date}.")

    active_trips = trips[trips["service_id"].isin(active_services)]
    if active_services and active_trips.empty:
        errors.append(
            "No trips remain for the representative date after route/agency filters."
        )

    stop_times = _fill_time_fallbacks(stop_times)
    missing_both_times = _blank(stop_times.get("departure_time")) & _blank(
        stop_times.get("arrival_time")
    )
    if bool(missing_both_times.any()):
        msg = "Some stop_times rows have neither arrival_time nor departure_time."
        if request.interpolate_stop_times:
            warnings.append(
                f"{msg} Interpolation is enabled, but endpoints still matter."
            )
        else:
            warnings.append(
                f"{msg} Enable interpolation only if the feed has timing points."
            )

    usable_stops = _usable_stops(stops)
    if usable_stops.empty:
        errors.append("No stops have usable WGS84 coordinates.")

    in_window_stop_times = _in_window_stop_times(
        stop_times,
        active_trips,
        request.time_window,
    )
    in_window_trip_ids = set(in_window_stop_times["trip_id"].astype(str))
    if active_services and active_trips is not None and len(in_window_trip_ids) == 0:
        errors.append(
            f"No trips run inside the {request.time_window} analysis window "
            f"on {request.representative_date}."
        )

    served_stop_ids = set(in_window_stop_times["stop_id"].astype(str))
    usable_stop_ids = set(usable_stops["stop_id"].astype(str))
    served_usable_stop_ids = served_stop_ids & usable_stop_ids
    if in_window_trip_ids and not served_usable_stop_ids:
        errors.append("No in-window trips serve stops with usable WGS84 coordinates.")

    usable_stops_in_aoi = _stops_in_bbox(usable_stops, request.bbox)
    usable_stop_ids_in_aoi = set(usable_stops_in_aoi["stop_id"].astype(str))
    served_stop_ids_in_aoi = served_stop_ids & usable_stop_ids_in_aoi
    in_window_trip_ids_in_aoi = set(
        in_window_stop_times.loc[
            in_window_stop_times["stop_id"].isin(usable_stop_ids_in_aoi), "trip_id"
        ].astype(str)
    )
    if request.bbox is not None and in_window_trip_ids and not served_stop_ids_in_aoi:
        errors.append(
            "GTFS feed has service on this date and time window, but no in-window "
            "served stops fall inside the project area."
        )

    if "direction_id" not in trips.columns:
        warnings.append(
            "trips.txt has no direction_id column; direction splitting will be disabled."
        )
    elif active_trips["direction_id"].replace("", pd.NA).dropna().empty:
        warnings.append(
            "Active trips have no usable direction_id values; direction splitting will be disabled."
        )

    summary = _summary(
        tables,
        trips=trips,
        active_services=active_services,
        active_trips=active_trips,
        in_window_trip_ids=in_window_trip_ids,
        usable_stop_count=len(usable_stops),
        usable_stop_count_in_aoi=len(usable_stops_in_aoi),
        served_stop_count=len(served_stop_ids),
        served_stop_count_in_aoi=len(served_stop_ids_in_aoi),
        in_window_trip_count_in_aoi=len(in_window_trip_ids_in_aoi),
    )
    return _result(
        errors=errors,
        warnings=warnings,
        suggested_dates=_suggest_dates(tables),
        summary=summary,
    )


def _read_tables(path: Path, errors: list[str]) -> dict[str, pd.DataFrame]:
    with ZipFile(path) as zf:
        names = {Path(n).name: n for n in zf.namelist() if not n.endswith("/")}
        missing = sorted(_REQUIRED_FILES - set(names))
        if missing:
            errors.extend(f"Missing required GTFS file: {name}" for name in missing)
            return {}
        if "calendar.txt" not in names and "calendar_dates.txt" not in names:
            errors.append(
                "Missing service calendar: provide calendar.txt or calendar_dates.txt."
            )
            return {}
        wanted = set(_REQUIRED_FILES) | {
            "calendar.txt",
            "calendar_dates.txt",
            "feed_info.txt",
        }
        tables: dict[str, pd.DataFrame] = {}
        for name in sorted(wanted & set(names)):
            with zf.open(names[name]) as fh:
                tables[name] = pd.read_csv(fh, dtype=str, keep_default_na=False)
        return tables


def _validate_required_columns(
    tables: dict[str, pd.DataFrame], errors: list[str]
) -> None:
    for name, required in _REQUIRED_COLUMNS.items():
        missing_columns = sorted(required - set(tables[name].columns))
        errors.extend(
            f"{name} is missing required column: {col}" for col in missing_columns
        )
    if (
        "departure_time" not in tables["stop_times.txt"].columns
        and "arrival_time" not in tables["stop_times.txt"].columns
    ):
        errors.append(
            "stop_times.txt needs arrival_time or departure_time for headway analysis."
        )
    if "calendar.txt" in tables:
        missing_calendar_columns = {
            "service_id",
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
            "start_date",
            "end_date",
        } - set(tables["calendar.txt"].columns)
        errors.extend(
            f"calendar.txt is missing required column: {col}"
            for col in sorted(missing_calendar_columns)
        )
    if "calendar_dates.txt" in tables:
        missing_calendar_date_columns = {"service_id", "date", "exception_type"} - set(
            tables["calendar_dates.txt"].columns
        )
        errors.extend(
            f"calendar_dates.txt is missing required column: {col}"
            for col in sorted(missing_calendar_date_columns)
        )


def _validate_nonblank_values(
    tables: dict[str, pd.DataFrame], errors: list[str]
) -> None:
    critical_columns: dict[str, set[str]] = {
        "stops.txt": {"stop_id", "stop_lat", "stop_lon"},
        "routes.txt": {"route_id", "route_type"},
        "trips.txt": {"route_id", "service_id", "trip_id"},
        "stop_times.txt": {"trip_id", "stop_id", "stop_sequence"},
    }
    for name, columns in critical_columns.items():
        table = tables[name]
        for column in sorted(columns):
            blank_count = int(_blank(table[column]).sum())
            if blank_count:
                errors.append(
                    f"{name} has blank values in ingestion-critical column {column}: "
                    f"{blank_count} row(s)."
                )


def _validate_references(tables: dict[str, pd.DataFrame], errors: list[str]) -> None:
    routes = set(tables["routes.txt"]["route_id"])
    stops = set(tables["stops.txt"]["stop_id"])
    trips = set(tables["trips.txt"]["trip_id"])
    bad_trip_routes = set(tables["trips.txt"]["route_id"]) - routes
    bad_stop_time_trips = set(tables["stop_times.txt"]["trip_id"]) - trips
    bad_stop_time_stops = set(tables["stop_times.txt"]["stop_id"]) - stops
    if bad_trip_routes:
        errors.append(
            f"trips.txt references unknown route_id values: {len(bad_trip_routes)}."
        )
    if bad_stop_time_trips:
        errors.append(
            f"stop_times.txt references unknown trip_id values: {len(bad_stop_time_trips)}."
        )
    if bad_stop_time_stops:
        errors.append(
            f"stop_times.txt references unknown stop_id values: {len(bad_stop_time_stops)}."
        )
    service_ids = _known_service_ids(tables)
    bad_services = set(tables["trips.txt"]["service_id"]) - service_ids
    if bad_services:
        errors.append(
            f"trips.txt references unknown service_id values: {len(bad_services)}."
        )


def _apply_trip_filters(
    trips: pd.DataFrame,
    routes: pd.DataFrame,
    request: GtfsPreflightRequest,
    errors: list[str],
    warnings: list[str],
) -> pd.DataFrame:
    if request.route_types is not None:
        route_type_values = {str(v) for v in request.route_types}
        keep_routes = routes[routes["route_type"].isin(route_type_values)]["route_id"]
        trips = trips[trips["route_id"].isin(set(keep_routes))]
        if trips.empty:
            errors.append("No trips remain after route_types filtering.")
    if request.agency_ids is not None:
        if "agency_id" not in routes.columns:
            warnings.append(
                "agency_ids filter ignored because routes.txt has no agency_id column."
            )
        else:
            keep_routes = routes[routes["agency_id"].isin(set(request.agency_ids))][
                "route_id"
            ]
            trips = trips[trips["route_id"].isin(set(keep_routes))]
            if trips.empty:
                errors.append("No trips remain after agency_ids filtering.")
    return trips


def _active_services(tables: dict[str, pd.DataFrame], yyyymmdd: str) -> set[str]:
    active: set[str] = set()
    if "calendar.txt" in tables:
        cal = tables["calendar.txt"]
        dt = date(int(yyyymmdd[:4]), int(yyyymmdd[4:6]), int(yyyymmdd[6:8]))
        weekday_col = [
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        ][dt.weekday()]
        mask = (
            (cal["start_date"] <= yyyymmdd)
            & (cal["end_date"] >= yyyymmdd)
            & (cal[weekday_col] == "1")
        )
        active.update(cal.loc[mask, "service_id"].astype(str))
    if "calendar_dates.txt" in tables:
        cd = tables["calendar_dates.txt"]
        day = cd[cd["date"] == yyyymmdd]
        active.difference_update(
            day.loc[day["exception_type"] == "2", "service_id"].astype(str)
        )
        active.update(day.loc[day["exception_type"] == "1", "service_id"].astype(str))
    return active


def _known_service_ids(tables: dict[str, pd.DataFrame]) -> set[str]:
    ids: set[str] = set()
    if "calendar.txt" in tables:
        ids.update(tables["calendar.txt"]["service_id"].astype(str))
    if "calendar_dates.txt" in tables:
        ids.update(tables["calendar_dates.txt"]["service_id"].astype(str))
    return ids


def _fill_time_fallbacks(stop_times: pd.DataFrame) -> pd.DataFrame:
    stop_times = stop_times.copy()
    if "arrival_time" not in stop_times.columns:
        stop_times["arrival_time"] = ""
    if "departure_time" not in stop_times.columns:
        stop_times["departure_time"] = ""
    dep_blank = _blank(stop_times["departure_time"])
    arr_blank = _blank(stop_times["arrival_time"])
    stop_times.loc[dep_blank & ~arr_blank, "departure_time"] = stop_times.loc[
        dep_blank & ~arr_blank, "arrival_time"
    ]
    stop_times.loc[arr_blank & ~dep_blank, "arrival_time"] = stop_times.loc[
        arr_blank & ~dep_blank, "departure_time"
    ]
    return stop_times


def _in_window_trip_ids(
    stop_times: pd.DataFrame,
    active_trips: pd.DataFrame,
    window: TCQSMTimeWindow,
) -> set[str]:
    return set(
        _in_window_stop_times(stop_times, active_trips, window)["trip_id"].astype(str)
    )


def _in_window_stop_times(
    stop_times: pd.DataFrame,
    active_trips: pd.DataFrame,
    window: TCQSMTimeWindow,
) -> pd.DataFrame:
    if active_trips.empty:
        return stop_times.iloc[0:0].copy()
    start, end = time_window_to_hhmm(window)
    start_s = _time_to_seconds(start)
    end_s = _time_to_seconds(end)
    active_ids = set(active_trips["trip_id"])
    st = stop_times[stop_times["trip_id"].isin(active_ids)].copy()
    if st.empty:
        return st
    seconds = st["departure_time"].map(_maybe_time_to_seconds)
    st = st[seconds.notna()]
    seconds = seconds[seconds.notna()].astype(int)
    if start_s <= end_s:
        st = st[(seconds >= start_s) & (seconds < end_s)]
    else:
        st = st[(seconds >= start_s) | (seconds < end_s)]
    return st


def _usable_stops(stops: pd.DataFrame) -> pd.DataFrame:
    lat = pd.to_numeric(stops["stop_lat"], errors="coerce")
    lon = pd.to_numeric(stops["stop_lon"], errors="coerce")
    return stops[(lat >= -90) & (lat <= 90) & (lon >= -180) & (lon <= 180)]


def _stops_in_bbox(stops: pd.DataFrame, bbox: BBox | None) -> pd.DataFrame:
    if bbox is None or stops.empty:
        return stops.iloc[0:0].copy()
    west, south, east, north = bbox
    lat = pd.to_numeric(stops["stop_lat"], errors="coerce")
    lon = pd.to_numeric(stops["stop_lon"], errors="coerce")
    return stops[(lon >= west) & (lon <= east) & (lat >= south) & (lat <= north)]


def _suggest_dates(tables: dict[str, pd.DataFrame], limit: int = 5) -> list[str]:
    if not tables:
        return []
    dates: list[str] = []
    if "calendar.txt" in tables:
        cal = tables["calendar.txt"]
        for _, row in cal.iterrows():
            start = str(row.get("start_date", ""))
            end = str(row.get("end_date", ""))
            if len(start) != 8 or len(end) != 8:
                continue
            current = date(int(start[:4]), int(start[4:6]), int(start[6:8]))
            stop = date(int(end[:4]), int(end[4:6]), int(end[6:8]))
            for _ in range(31):
                if current > stop:
                    break
                ymd = current.strftime("%Y%m%d")
                if row.get(_weekday_name(current), "") == "1" and ymd not in dates:
                    dates.append(ymd)
                if len(dates) >= limit:
                    return dates
                current += timedelta(days=1)
    if "calendar_dates.txt" in tables:
        added = (
            tables["calendar_dates.txt"]
            .loc[tables["calendar_dates.txt"]["exception_type"] == "1", "date"]
            .astype(str)
            .sort_values()
        )
        for ymd in added:
            if ymd not in dates:
                dates.append(ymd)
            if len(dates) >= limit:
                return dates
    return dates


def _summary(
    tables: dict[str, pd.DataFrame],
    *,
    trips: pd.DataFrame | None = None,
    active_services: set[str] | None = None,
    active_trips: pd.DataFrame | None = None,
    in_window_trip_ids: set[str] | None = None,
    usable_stop_count: int | None = None,
    usable_stop_count_in_aoi: int = 0,
    served_stop_count: int = 0,
    served_stop_count_in_aoi: int = 0,
    in_window_trip_count_in_aoi: int = 0,
) -> GtfsPreflightSummary:
    if not tables:
        return GtfsPreflightSummary()
    routes = tables.get("routes.txt", pd.DataFrame())
    stops = tables.get("stops.txt", pd.DataFrame())
    feed_title = None
    if (
        "feed_info.txt" in tables
        and "feed_publisher_name" in tables["feed_info.txt"].columns
    ):
        values = (
            tables["feed_info.txt"]["feed_publisher_name"].replace("", pd.NA).dropna()
        )
        feed_title = str(values.iloc[0]) if not values.empty else None
    agencies = _agency_names(tables)
    route_types: list[int] = []
    if "route_type" in routes.columns:
        route_types = sorted(
            int(v)
            for v in pd.to_numeric(routes["route_type"], errors="coerce")
            .dropna()
            .unique()
        )
    return GtfsPreflightSummary(
        feed_title=feed_title,
        agency_names=agencies,
        service_start_date=_service_bound(tables, "start"),
        service_end_date=_service_bound(tables, "end"),
        active_service_count=len(active_services or set()),
        active_trip_count=0 if active_trips is None else len(active_trips),
        in_window_trip_count=len(in_window_trip_ids or set()),
        stop_count=0 if stops.empty else len(stops),
        usable_stop_count=usable_stop_count if usable_stop_count is not None else 0,
        usable_stop_count_in_aoi=usable_stop_count_in_aoi,
        served_stop_count=served_stop_count,
        served_stop_count_in_aoi=served_stop_count_in_aoi,
        in_window_trip_count_in_aoi=in_window_trip_count_in_aoi,
        route_types=route_types,
        agencies=agencies,
        direction_split_usable=_direction_split_usable(
            trips if trips is not None else tables.get("trips.txt", pd.DataFrame()),
            active_trips,
        ),
    )


def _service_bound(
    tables: dict[str, pd.DataFrame], which: Literal["start", "end"]
) -> str | None:
    values: list[str] = []
    if "calendar.txt" in tables:
        col = "start_date" if which == "start" else "end_date"
        if col in tables["calendar.txt"].columns:
            values.extend(tables["calendar.txt"][col].astype(str))
    if (
        "calendar_dates.txt" in tables
        and "date" in tables["calendar_dates.txt"].columns
    ):
        values.extend(tables["calendar_dates.txt"]["date"].astype(str))
    values = [v for v in values if len(v) == 8 and v.isdigit()]
    if not values:
        return None
    return min(values) if which == "start" else max(values)


def _direction_split_usable(
    trips: pd.DataFrame, active_trips: pd.DataFrame | None = None
) -> bool:
    if "direction_id" not in trips.columns:
        return False
    frame = active_trips if active_trips is not None else trips
    values = frame["direction_id"].replace("", pd.NA).dropna().astype(str)
    return not values.empty


def _agency_names(tables: dict[str, pd.DataFrame]) -> list[str]:
    if "agency.txt" not in tables or "agency_name" not in tables["agency.txt"].columns:
        return []
    return sorted(
        {
            str(v)
            for v in tables["agency.txt"]["agency_name"]
            .replace("", pd.NA)
            .dropna()
            .tolist()
        }
    )


def _weekday_name(d: date) -> str:
    return [
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    ][d.weekday()]


def _parse_representative_date(value: str) -> date | None:
    if len(value) != 8 or not value.isdigit():
        return None
    try:
        return date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except ValueError:
        return None


def _blank(series: pd.Series[Any] | None) -> pd.Series[Any]:
    if series is None:
        return pd.Series([True])
    return series.astype(str).str.strip().eq("")


def _maybe_time_to_seconds(value: object) -> int | None:
    try:
        return _time_to_seconds(str(value))
    except ValueError:
        return None


def _time_to_seconds(value: str) -> int:
    parts = value.split(":")
    if len(parts) != 3:
        raise ValueError(value)
    h, m, s = (int(p) for p in parts)
    if m < 0 or m > 59 or s < 0 or s > 59 or h < 0:
        raise ValueError(value)
    return h * 3600 + m * 60 + s


def _result(
    *,
    errors: list[str],
    warnings: list[str],
    suggested_dates: list[str] | None = None,
    summary: GtfsPreflightSummary | None = None,
) -> GtfsPreflightResult:
    status: PreflightStatus = "error" if errors else "warning" if warnings else "ok"
    return GtfsPreflightResult(
        status=status,
        errors=errors,
        warnings=warnings,
        suggested_dates=suggested_dates or [],
        summary=summary or GtfsPreflightSummary(),
    )


__all__ = [
    "GtfsPreflightRequest",
    "GtfsPreflightResult",
    "GtfsPreflightSummary",
    "preflight_gtfs_feed",
]
