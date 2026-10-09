"""Per-stop headway the way legacy GHSCI works it out (``_gtfs_utils.get_hlc_stop_frequency``).

gtfs-kit reports the mean gap between a stop's consecutive departures in the window.
Legacy does not look at gaps. For each stop, each direction and each service date it
counts the departures whose ``departure_time`` falls in ``[start, end)`` (compared as
TEXT, ``'07:00:00' <= t < '19:00:00'``), takes ``round(window_minutes / departures)``
(half to even), averages those whole minutes over the dates the stop is served, and keeps
the lower of the two directions. A trip with no ``direction_id`` is a direction of its own
(-1). Each transport mode is worked out on its own, from the trips of the routes of one
``route_type``, and a stop in two modes appears twice; a stop is "frequent" when any of its
rows is, so here the stop carries the lowest of its modes' headways. A ``frequencies.txt``
entry for a trip replaces the departure count for the stops of that trip: the average of
``headway_secs`` weighted by the hours of its window inside the analysis window.

What differs from gtfs-kit, for the same feed: a stop with one departure has a headway (the
whole window), the window excludes its end, a day's headway is a whole number of minutes,
and ``frequencies.txt`` is read at all.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ghsci.loaders.builtins._gtfs_calendar import active_service_ids

#: One mode per route type: legacy's ``GTFS_DEFAULTS['default_modes']`` (Tram, Metro, Rail,
#: Bus, Ferry, Cable tram, Aerial lift, Funicular, Trolleybus, Monorail). A route of any
#: other type belongs to no mode, so its stops are never in legacy's table.
LEGACY_MODE_ROUTE_TYPES: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6, 7, 11, 12)

_COLUMNS = ["stop_id", "mean_headway", "headway_p85", "service_coverage"]


def legacy_stop_stats(
    feed: Any,
    *,
    dates: list[str],
    time_start: str,
    time_end: str,
    split_directions: bool,
) -> pd.DataFrame:
    """``stop_id, mean_headway, headway_p85, service_coverage`` for every stop with a
    departure in the window, one row per stop (the shape ``reduce_stop_stats`` returns)."""
    from ghsci.loaders.builtins.gtfs import reduce_stop_stats

    routes = feed.routes[["route_id", "route_type"]]
    trips = feed.trips.merge(routes, on="route_id", how="left")
    trips["direction"] = (
        trips["direction_id"].fillna(-1).astype(int)
        if split_directions and "direction_id" in trips.columns
        else 0
    )
    trips["service_id"] = trips["service_id"].astype(str)
    stop_times = feed.stop_times[["trip_id", "stop_id", "departure_time"]]
    window_minutes = int((_seconds(time_end) - _seconds(time_start)) // 60)
    services = {
        d: active_service_ids(feed.calendar, feed.calendar_dates, d) for d in dates
    }
    frequencies = getattr(feed, "frequencies", None)

    per_mode: list[pd.DataFrame] = []
    for route_type in LEGACY_MODE_ROUTE_TYPES:
        mode_trips = trips[trips["route_type"] == route_type]
        if mode_trips.empty:
            continue
        mode_times = stop_times[stop_times["trip_id"].isin(mode_trips["trip_id"])]
        departure = mode_times["departure_time"]
        in_window = (
            departure.notna() & (departure >= time_start) & (departure < time_end)
        )
        rows = mode_times.loc[in_window, ["trip_id", "stop_id"]].merge(
            mode_trips[["trip_id", "service_id", "direction"]], on="trip_id"
        )
        per_date = []
        for d in dates:
            day = rows[rows["service_id"].isin(services[d])]
            counts = (
                day.groupby(["direction", "stop_id"]).size().rename("n").reset_index()
            )
            counts["date"] = d
            per_date.append(counts)
        counts = pd.concat(per_date, ignore_index=True) if per_date else pd.DataFrame()
        if counts.empty:
            stats = pd.DataFrame(columns=_COLUMNS)
        else:
            counts["mean_headway"] = np.rint(window_minutes / counts["n"])
            counts["direction_id"] = counts["direction"]
            stats = reduce_stop_stats(
                counts, dates=dates, split_directions=split_directions
            )
        if frequencies is not None and len(frequencies):
            stats = _frequency_override(
                stats,
                frequencies=frequencies,
                mode_trips=mode_trips,
                all_stop_times=stop_times,
                services=services,
                time_start=time_start,
                time_end=time_end,
            )
        per_mode.append(stats)

    if not per_mode or all(s.empty for s in per_mode):
        return pd.DataFrame(columns=_COLUMNS)
    both = pd.concat([s for s in per_mode if not s.empty], ignore_index=True)
    return both.groupby("stop_id", as_index=False).agg(
        mean_headway=("mean_headway", "min"),
        headway_p85=("headway_p85", "min"),
        service_coverage=("service_coverage", "max"),
    )[_COLUMNS]


def _frequency_override(
    stats: pd.DataFrame,
    *,
    frequencies: pd.DataFrame,
    mode_trips: pd.DataFrame,
    all_stop_times: pd.DataFrame,
    services: dict[str, set[str]],
    time_start: str,
    time_end: str,
) -> pd.DataFrame:
    """The stops of every frequency-based trip of the mode take the weighted average of
    ``headway_secs`` (minutes) in place of their departure-count headway."""
    freq = frequencies[
        frequencies["trip_id"].astype(str).isin(mode_trips["trip_id"].astype(str))
    ].copy()
    if freq.empty:
        return stats
    freq["weight"] = [
        _weight_hours(a, b, time_start, time_end)
        for a, b in zip(freq["start_time"], freq["end_time"], strict=True)
    ]
    freq = freq[freq["weight"] > 0]
    if freq.empty:
        return stats
    freq["trip_id"] = freq["trip_id"].astype(str)
    days = pd.concat(
        [
            pd.DataFrame(
                {
                    "trip_id": active["trip_id"].astype(str),
                    "direction": active["direction"],
                }
            ).assign(date=d)
            for d, ids in services.items()
            for active in [mode_trips[mode_trips["service_id"].isin(ids)]]
        ],
        ignore_index=True,
    )
    stops = all_stop_times[["trip_id", "stop_id"]].assign(
        trip_id=all_stop_times["trip_id"].astype(str)
    )
    rows = days.merge(freq, on="trip_id").merge(stops, on="trip_id")
    if rows.empty:
        return stats
    rows["weighted"] = rows["headway_secs"] * rows["weight"]
    by_direction = rows.groupby(["stop_id", "direction"])
    average = by_direction["weighted"].sum() / by_direction["weight"].sum()
    minutes = average.groupby("stop_id").min() / 60
    replaced = pd.DataFrame(
        {
            "stop_id": minutes.index,
            "mean_headway": minutes.to_numpy(),
            "headway_p85": minutes.to_numpy(),
            "service_coverage": 1.0,
        }
    )
    kept = stats[~stats["stop_id"].isin(replaced["stop_id"])]
    return pd.concat([replaced, kept], ignore_index=True)


def _seconds(hhmmss: str) -> int:
    h, m, s = (int(x) for x in hhmmss.split(":"))
    return h * 3600 + m * 60 + s


def _hours(hhmmss: str) -> float:
    h, m, s = (int(x) for x in str(hhmmss).split(":"))
    return h + m / 60.0 + s / 3600.0


def _weight_hours(
    start_time: str, end_time: str, start_hour: str, end_hour: str
) -> float:
    """Hours of ``[start_time, end_time]`` inside ``[start_hour, end_hour]``, rounded to
    one decimal (legacy ``weight_hours``)."""
    a, b, lo, hi = (
        _hours(start_time),
        _hours(end_time),
        _hours(start_hour),
        _hours(end_hour),
    )

    def not_neg(x: float) -> float:
        return max(x, 0.0)

    return round(not_neg(not_neg(b - a) - not_neg(lo - a) - not_neg(b - hi)), 1)
