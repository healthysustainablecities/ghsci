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

``corrected=True`` (``headway_model="legacy_corrected"``) is the same counter with two rules
that depend on how a feed is WRITTEN, not on its service, put right, and a third made visible:

- **Times are times.** Legacy compares ``departure_time`` as text, so ``7:15:00`` (GTFS allows
  ``H:MM:SS``) is not in ``['07:00:00', '19:00:00')`` and every 07:00-09:59 departure of a feed
  with unpadded hours is lost. Here the times are read as seconds (``24:30:00`` is 88,200).
- **A departure is a departure.** Legacy counts every stop time in the window, so the last stop of
  a trip, where nobody can board, counts. Here a stop time with no next stop in its trip, and one
  with ``pickup_type`` 1 (no pickup), is not a departure. (A row with no ``stop_sequence`` or no
  ``stop_id`` is not a stop time of the trip.)
- **A direction that is not known is said so.** Legacy puts a trip with no ``direction_id`` in a
  direction of its own (-1), so for a feed that leaves the field out the two directions of a street
  are one group and the headway is half what either direction has. That is what gtfs-kit and
  ArcGIS do too, and no established tool infers the direction instead (tidytransit, ArcGIS and
  Cal-ITP use the field; OneBusAway infers a STOP's direction from shapes and abstains where it
  is ambiguous), so the grouping is legacy's and each stop that has a counted departure from a trip
  with no ``direction_id`` is returned with ``directions_labelled`` False (the loader stores
  ``split_directions`` False on it). Measured on Las Palmas with the labels removed: inferring a
  direction from the next stop was exact for 79 % of stops against 74 % for pooling, and wrong the
  other way for 9 % (see ``METHODOLOGY_DECISIONS.md``).

One more legacy rule is not changed here because the stop table already carries what it needs:
the headway is averaged over the dates the stop is served, so a stop served one weekday in five
is reported with that day's headway. Its ``service_coverage`` (the share of the requested dates
with service) is stored, and the methodology's ``gtfs_coverage_gate`` is what reads it.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ghsci.loaders.builtins._gtfs_calendar import active_service_ids, feed_time_seconds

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
    corrected: bool = False,
) -> pd.DataFrame:
    """``stop_id, mean_headway, headway_p85, service_coverage`` for every stop with a
    departure in the window, one row per stop (the shape ``reduce_stop_stats`` returns).

    ``corrected`` is the counter with the feed-writing dependencies put right (module doc); it
    adds a boolean column ``directions_labelled``: every counted departure at the stop is of a
    trip that has a ``direction_id``."""
    from ghsci.loaders.builtins.gtfs import reduce_stop_stats

    routes = feed.routes[["route_id", "route_type"]]
    trips = feed.trips.merge(routes, on="route_id", how="left")
    trips["direction"] = (
        trips["direction_id"].fillna(-1).astype(int)
        if split_directions and "direction_id" in trips.columns
        else 0
    )
    trips["service_id"] = trips["service_id"].astype(str)
    if corrected:
        trips["labelled"] = (
            pd.to_numeric(trips["direction_id"], errors="coerce").notna()
            if "direction_id" in trips.columns
            else False
        )
    stop_times = (
        _boardable(feed.stop_times)
        if corrected
        else feed.stop_times[["trip_id", "stop_id", "departure_time"]]
    )
    window_minutes = int((_seconds(time_end) - _seconds(time_start)) // 60)
    services = {
        d: active_service_ids(feed.calendar, feed.calendar_dates, d) for d in dates
    }
    counted_services = set().union(*services.values())
    frequencies = getattr(feed, "frequencies", None)

    per_mode: list[pd.DataFrame] = []
    for route_type in LEGACY_MODE_ROUTE_TYPES:
        mode_trips = trips[trips["route_type"] == route_type]
        if mode_trips.empty:
            continue
        # Only the trips that run on some analysed day are ever counted: the rest
        # are dropped before the joins (a city feed's other periods are most of it).
        running = mode_trips[mode_trips["service_id"].isin(counted_services)]
        mode_times = stop_times[stop_times["trip_id"].isin(running["trip_id"])]
        departure = mode_times["departure_time"]
        in_window: Any  # an array when the times are read as seconds, a Series as text
        if corrected:
            seconds = _departure_seconds(departure)
            in_window = (seconds >= _seconds(time_start)) & (
                seconds < _seconds(time_end)
            )
        else:
            in_window = (
                departure.notna() & (departure >= time_start) & (departure < time_end)
            )
        rows = mode_times.loc[in_window, ["trip_id", "stop_id"]].merge(
            running[
                [
                    "trip_id",
                    "service_id",
                    "direction",
                    *(["labelled"] if corrected else []),
                ]
            ],
            on="trip_id",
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
            if corrected:
                counted = rows[rows["service_id"].isin(counted_services)]
                stats = stats.merge(
                    counted.groupby("stop_id")["labelled"]
                    .all()
                    .rename("directions_labelled")
                    .reset_index(),
                    on="stop_id",
                    how="left",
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
    if corrected:
        both["directions_labelled"] = (
            both["directions_labelled"].fillna(True).astype(bool)
        )
    return both.groupby("stop_id", as_index=False).agg(
        mean_headway=("mean_headway", "min"),
        headway_p85=("headway_p85", "min"),
        service_coverage=("service_coverage", "max"),
        **(
            {"directions_labelled": ("directions_labelled", "all")} if corrected else {}
        ),
    )[_COLUMNS + (["directions_labelled"] if corrected else [])]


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
                    **(
                        {"labelled": active["labelled"]} if "labelled" in active else {}
                    ),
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
    # The share of the analysed days a frequency trip runs at the stop, or the
    # stop's own counted share if that is higher.
    coverage = rows.groupby("stop_id")["date"].nunique().reindex(minutes.index) / len(
        services
    )
    counted = stats.set_index("stop_id")["service_coverage"].astype(float)
    replaced = pd.DataFrame(
        {
            "stop_id": minutes.index,
            "mean_headway": minutes.to_numpy(),
            "headway_p85": minutes.to_numpy(),
            "service_coverage": np.fmax(
                coverage.to_numpy(),
                counted.reindex(minutes.index).to_numpy(),
            ),
        }
    )
    if "labelled" in rows:
        replaced["directions_labelled"] = (
            rows.groupby("stop_id")["labelled"].all().reindex(minutes.index).to_numpy()
        )
    kept = stats[~stats["stop_id"].isin(replaced["stop_id"])]
    return pd.concat([replaced, kept], ignore_index=True)


def _boardable(stop_times: pd.DataFrame) -> pd.DataFrame:
    """The stop times where a rider can board: not the last stop of a trip (no next stop) and not
    a ``pickup_type`` of 1. A row with no ``stop_sequence`` or no ``stop_id`` is not a stop time
    of the trip (it would otherwise sort last and become its last stop)."""
    columns = ["trip_id", "stop_id", "departure_time"]
    st = stop_times[columns + [c for c in ("pickup_type",) if c in stop_times]].copy()
    sequence = (
        pd.to_numeric(stop_times["stop_sequence"], errors="coerce")
        if "stop_sequence" in stop_times
        else pd.Series(np.arange(len(stop_times)), index=stop_times.index)
    )
    st = st.assign(_sequence=sequence)
    st = st[(st["_sequence"].notna() & st["stop_id"].notna()).to_numpy(dtype=bool)]
    # By stop sequence (stable: a tie keeps the file's order); each trip's rows stay in order.
    st = st.sort_values("_sequence", kind="stable")
    keep = (
        st.groupby("trip_id", sort=False)["stop_id"]
        .shift(-1)
        .notna()
        .to_numpy(dtype=bool)
    )
    if "pickup_type" in st:
        # float64: a nullable integer column (gtfs-kit's) compares a missing value to 1 as
        # NA, which would drop the row; a missing pickup_type is 0, regular pickup.
        pickup = pd.to_numeric(st["pickup_type"], errors="coerce").astype("float64")
        keep = keep & (pickup != 1).to_numpy(dtype=bool)
    return st.loc[keep, columns]


def _departure_seconds(departure: pd.Series) -> np.ndarray:
    """``departure_time`` in seconds after midnight (``H:MM:SS`` or ``HH:MM:SS``, past 24:00:00
    allowed); NaN where it is missing or not a time. Each distinct string is parsed once."""
    codes, unique = pd.factorize(departure)
    if len(unique) == 0:
        return np.full(len(departure), np.nan)
    parsed = feed_time_seconds(pd.Series(unique)).to_numpy(dtype="float64")
    return np.where(codes >= 0, parsed[np.maximum(codes, 0)], np.nan)


def _seconds(hhmmss: str) -> int:
    h, m, s = (int(x) for x in hhmmss.split(":"))
    return h * 3600 + m * 60 + s


def _hours(hhmmss: str) -> float:
    """NaN for a time that is not ``H:MM:SS`` (blank, a typo), which then weighs nothing:
    gtfs-kit's frequency expansion skips such a row too. It failed the run uncoded."""
    try:
        h, m, s = (int(x) for x in str(hhmmss).split(":"))
        return h + m / 60.0 + s / 3600.0
    except (ValueError, OverflowError):
        return float("nan")


def _weight_hours(
    start_time: str, end_time: str, start_hour: str, end_hour: str
) -> float:
    """Hours of ``[start_time, end_time]`` inside ``[start_hour, end_hour]``, rounded to
    one decimal (legacy ``weight_hours``); NaN, so no weight, when a time is not one."""
    a, b, lo, hi = (
        _hours(start_time),
        _hours(end_time),
        _hours(start_hour),
        _hours(end_hour),
    )

    def not_neg(x: float) -> float:
        return max(x, 0.0)

    return round(not_neg(not_neg(b - a) - not_neg(lo - a) - not_neg(b - hi)), 1)
