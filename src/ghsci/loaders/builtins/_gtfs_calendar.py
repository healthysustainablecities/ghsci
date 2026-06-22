"""Shared GTFS calendar + service-window primitives.

The preflight (:mod:`_gtfs_preflight`, operating on raw ``dict[str, pd.DataFrame]``
tables read straight from the zip — every column a string) and the loader
(:mod:`gtfs`, operating on a gtfs-kit ``feed`` whose tables are normalized to
int/NaN dtypes) both need to answer the same questions: which ``service_id``\\ s
run on a date, which ``stop_times`` fall inside a TCQSM window, and the
arrival/departure fallback. They used to implement each twice — and the two
implementations feed the **served-stop count**, a load-bearing parity number, so
their drifting was a real hazard (the exact thing the Codex reviews kept patching
on one side but not the other).

These primitives operate on plain DataFrames and are deliberately
**dtype-agnostic**, so both representations route through one implementation:

- weekday flags + ``exception_type`` are coerced with ``pd.to_numeric`` (handles
  raw ``"1"`` and gtfs-kit ``1`` alike);
- "blank" means NaN **or** empty/whitespace string (raw ``""`` vs gtfs-kit NaN);
- dates are compared as zero-padded ``YYYYMMDD`` strings (``.astype(str)``);
- times are parsed with ``pd.to_timedelta`` so GTFS >24h times (``"25:30:00"``,
  and the ``"30:00:00"`` night-window bound) and non-zero-padded times
  (``"9:30:00"``) all work, and out-of-range/garbage coerces to NaN (excluded).
"""

from __future__ import annotations

from datetime import date

import pandas as pd

_WEEKDAY_COLUMNS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


def weekday_column(d: date) -> str:
    """The GTFS ``calendar.txt`` weekday column for ``d``.

    Locale-independent by construction — NOT ``d.strftime("%A").lower()``, which
    localizes (a German locale would yield ``"montag"`` and silently match no
    column)."""
    return _WEEKDAY_COLUMNS[d.weekday()]


def _is_blank(series: pd.Series) -> pd.Series:
    """True where a cell is NaN OR an empty/whitespace string — covers both the
    preflight's raw-CSV blanks (``""``) and gtfs-kit's normalized ``NaN``."""
    return series.isna() | series.astype(str).str.strip().eq("")


def active_service_ids(
    calendar: pd.DataFrame | None,
    calendar_dates: pd.DataFrame | None,
    yyyymmdd: str,
) -> set[str]:
    """The ``service_id``\\ s active on ``yyyymmdd`` (a ``YYYYMMDD`` string).

    Honors ``calendar.txt`` (weekday flag + ``start_date``/``end_date`` range) and
    ``calendar_dates.txt`` (``exception_type`` 1 = add / 2 = remove). Exceptions
    are applied as remove-all-2s then add-all-1s, so a well-formed feed is
    order-independent."""
    active: set[str] = set()
    if calendar is not None and not calendar.empty:
        d = date(int(yyyymmdd[:4]), int(yyyymmdd[4:6]), int(yyyymmdd[6:8]))
        col = weekday_column(d)
        if col in calendar.columns:
            runs = pd.to_numeric(calendar[col], errors="coerce") == 1
            in_range = (calendar["start_date"].astype(str) <= yyyymmdd) & (
                calendar["end_date"].astype(str) >= yyyymmdd
            )
            active.update(calendar.loc[runs & in_range, "service_id"].astype(str))
    if calendar_dates is not None and not calendar_dates.empty:
        day = calendar_dates[calendar_dates["date"].astype(str) == yyyymmdd]
        exc = pd.to_numeric(day["exception_type"], errors="coerce")
        active.difference_update(day.loc[exc == 2, "service_id"].astype(str))
        active.update(day.loc[exc == 1, "service_id"].astype(str))
    return active


def fill_arrival_departure(stop_times: pd.DataFrame) -> pd.DataFrame:
    """Apply the GTFS arrival/departure fallback to ``stop_times`` (each is the
    other's fallback when blank), so a window/headway filter on ``departure_time``
    doesn't silently drop stops where only ``arrival_time`` is populated
    (legitimate per spec; common in older feeds).

    Returns a filled COPY when there is a blank to fill, or the **input unchanged**
    (same object) when there is nothing to fill — callers rely on that identity to
    skip work (e.g. the loader avoids copying the whole gtfs-kit feed). Idempotent.
    Handles a feed that dropped one of the two columns entirely (mirrors the
    present one). A feed missing BOTH time columns is returned unchanged (truly
    malformed — let downstream raise). Blank = NaN or empty/whitespace string."""
    if stop_times.empty:
        return stop_times
    has_arr = "arrival_time" in stop_times.columns
    has_dep = "departure_time" in stop_times.columns
    if not has_arr and not has_dep:
        return stop_times
    if has_arr and not has_dep:
        st = stop_times.copy()
        st["departure_time"] = st["arrival_time"]
        return st
    if has_dep and not has_arr:
        st = stop_times.copy()
        st["arrival_time"] = st["departure_time"]
        return st
    # Both columns present: only copy if there is actually a blank to fill, so a
    # clean feed is returned UNCHANGED (the loader relies on identity to skip
    # copying the whole gtfs-kit feed when nothing changed).
    dep_blank = _is_blank(stop_times["departure_time"])
    arr_blank = _is_blank(stop_times["arrival_time"])
    if not bool((dep_blank | arr_blank).any()):
        return stop_times
    st = stop_times.copy()
    st.loc[dep_blank & ~arr_blank, "departure_time"] = st.loc[
        dep_blank & ~arr_blank, "arrival_time"
    ]
    st.loc[arr_blank & ~dep_blank, "arrival_time"] = st.loc[
        arr_blank & ~dep_blank, "departure_time"
    ]
    return st


def _effective_seconds(stop_times: pd.DataFrame) -> pd.Series:
    """``departure_time`` (with ``arrival_time`` fallback) as seconds-since-midnight.

    ``pd.to_timedelta`` parses GTFS >24h times (``"25:30:00"``) and non-zero-padded
    times (``"9:30:00"``); anything unparseable becomes ``NaN`` (so it drops out of
    any window comparison, which is ``False`` against ``NaN``)."""
    if "departure_time" in stop_times.columns:
        dep = stop_times["departure_time"]
    else:
        dep = pd.Series(index=stop_times.index, dtype=object)
    if "arrival_time" in stop_times.columns:
        dep = dep.fillna(stop_times["arrival_time"])
    return pd.to_timedelta(dep, errors="coerce").dt.total_seconds()


def in_window_stop_times(
    stop_times: pd.DataFrame,
    active_trip_ids: set[str],
    *,
    start_hhmmss: str,
    end_hhmmss: str,
) -> pd.DataFrame:
    """The subset of ``stop_times`` whose ``trip_id`` is in ``active_trip_ids`` and
    whose effective time falls in ``[start, end)``.

    Compared as seconds-since-midnight (not lexicographically), so the GTFS >24h
    night-window bound ``"30:00:00"`` and cross-midnight departures sort correctly.
    A wrap-around window (``start > end``) is supported for generality, though the
    pinned TCQSM windows always encode the late-night bucket as 22:00–30:00 and so
    never wrap."""
    if not active_trip_ids or stop_times.empty:
        return stop_times.iloc[0:0].copy()
    st = stop_times[stop_times["trip_id"].astype(str).isin(active_trip_ids)].copy()
    if st.empty:
        return st
    secs = _effective_seconds(st)
    start_s = pd.to_timedelta(start_hhmmss).total_seconds()
    end_s = pd.to_timedelta(end_hhmmss).total_seconds()
    if start_s <= end_s:
        in_win = (secs >= start_s) & (secs < end_s)
    else:
        in_win = (secs >= start_s) | (secs < end_s)
    return st[in_win.fillna(False)]


__all__ = [
    "active_service_ids",
    "fill_arrival_departure",
    "in_window_stop_times",
    "weekday_column",
]
