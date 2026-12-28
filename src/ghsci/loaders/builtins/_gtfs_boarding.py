"""Regular pickup on the complete trip, before cutting to the analysis window."""

from __future__ import annotations

from copy import copy
from typing import Any

import pandas as pd

from ghsci.loaders.builtins._gtfs_calendar import active_service_ids, feed_time_seconds


def _regular(st: pd.DataFrame) -> pd.Series:
    seq = pd.to_numeric(st["stop_sequence"])
    ok = (
        seq.lt(seq.groupby(st["trip_id"], sort=False).transform("max"))
        & st["stop_id"].notna()
    )
    if "pickup_type" in st:
        pickup = st["pickup_type"]
        ok &= pickup.isna() | pd.to_numeric(pickup).eq(0)
    return ok


def legacy_boarding_feed(feed: Any, expanded: Any) -> Any:
    """Pass explicit schedules to the counter and only approximate bands to its override.

    GTFS Kit replaces every expanded template. For a trip with both kinds of
    band, retain its original ID solely for the approximate override. It must
    never contribute a standalone departure.
    """
    freq = feed.frequencies
    source = feed
    shared: set[str] = set()
    if freq is not None and len(freq) and "exact_times" in freq:
        exact = freq["exact_times"].fillna(0).eq(1)
        if exact.all():
            source = expanded
        elif exact.any():
            subset = copy(feed)
            subset.frequencies = freq.loc[exact]
            source = subset.expand_frequencies()
            source.frequencies = freq.loc[~exact]
            shared = set(subset.frequencies.trip_id) & set(source.frequencies.trip_id)
    result = copy(source)
    cols = ["trip_id", "stop_id", "departure_time"]
    st = source.stop_times
    calls = st.loc[_regular(st), cols]
    if source.frequencies is not None and len(source.frequencies):
        # The override needs the stop IDs. A template's clock time is never
        # an additional scheduled trip, even when its band is outside the window.
        calls.loc[calls.trip_id.isin(source.frequencies.trip_id), "departure_time"] = (
            None
        )
    if shared:
        trips = feed.trips.loc[feed.trips.trip_id.isin(shared)]
        result.trips = pd.concat([source.trips, trips], ignore_index=True)
        templates = feed.stop_times.loc[feed.stop_times.trip_id.isin(shared)]
        markers = templates.loc[_regular(templates), cols].assign(departure_time=None)
        calls = pd.concat([calls, markers], ignore_index=True)
    result.stop_times = calls
    return result


def boarding_days(
    feed: Any, dates: list[str], start: str, end: str, *, gaps: bool, split: bool
) -> tuple[pd.DataFrame, dict[str, int], dict[str, int]]:
    """One count per stop and day, plus the default mean of consecutive gaps.

    The gaps telescope to last minus first. Simultaneous calls still count.
    A single departure has no gap. Identical calendars can reuse a day's
    calculation, but each date retains its own weight in the final reduction.
    """
    st = feed.stop_times
    secs = feed_time_seconds(st["departure_time"])
    lo, hi = (pd.Timedelta(t).total_seconds() for t in (start, end))
    valid = _regular(st) & secs.ge(lo) & secs.lt(hi)
    calls = st.loc[valid, ["stop_id", "trip_id"]]
    keys = ["stop_id"]
    cols = ["trip_id", "service_id"]
    if gaps:
        calls = calls.assign(sec=secs[valid])
        if split:
            keys.append("direction_id")
            cols.append("direction_id")
    trips = feed.trips[cols]
    patterns: dict[frozenset[str], tuple[dict[str, int], pd.DataFrame | None]] = {}
    counts: dict[str, int] = {}
    days: dict[str, int] = {}
    pieces = []
    for date in dates:
        ids = frozenset(active_service_ids(feed.calendar, feed.calendar_dates, date))
        if ids not in patterns:
            day = calls.merge(trips[trips["service_id"].isin(ids)], on="trip_id")
            n = day.groupby("stop_id").size().to_dict()
            part = None
            if gaps and not day.empty:
                a = day.groupby(keys)["sec"].agg(["min", "max", "size"])
                intervals = (a["size"] - 1).replace(0, float("nan"))
                part = (
                    ((a["max"] - a["min"]) / intervals / 60)
                    .rename("mean_headway")
                    .reset_index()
                )
            patterns[ids] = (n, part)
        n, part = patterns[ids]
        for sid, num in n.items():
            counts[sid] = max(counts.get(sid, 0), num)
            days[sid] = days.get(sid, 0) + 1
        if part is not None:
            pieces.append(part.assign(date=date))
    return (
        (
            pd.concat(pieces, ignore_index=True)
            if pieces
            else pd.DataFrame(columns=["stop_id"])
        ),
        counts,
        days,
    )
