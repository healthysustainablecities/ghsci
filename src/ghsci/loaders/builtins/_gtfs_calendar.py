"""Shared GTFS calendar + service-window primitives.

The preflight (:mod:`_gtfs_preflight`, operating on raw ``dict[str, pd.DataFrame]``
tables read straight from the zip — every column a string) and the loader
(:mod:`gtfs`, operating on a gtfs-kit ``feed`` whose tables are normalized to
int/NaN dtypes) both need to answer the same questions: which ``service_id``\\ s
run on a date, which ``stop_times`` fall inside an analysis window, and the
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
- **window bounds** are parsed with gtfs-kit's ``timestr_to_seconds`` — the HEADWAY
  ENGINE's own parser (see the caveat below); **feed times** are parsed with
  ``pd.to_timedelta``, so GTFS >24h times (``"25:30:00"``, and the ``"30:00:00"``
  night-window bound) and non-zero-padded times (``"9:30:00"``) work and garbage
  coerces to NaN.

**A caveat that has already caused two bugs — read before touching the time parsing.**
These primitives are the served-stops **gate**. They are NOT the headway **engine**;
that is gtfs-kit's ``compute_stop_stats``, which parses times with ``timestr_to_seconds``
(``int(HH):int(MM):int(SS)``). ``pd.to_timedelta``'s grammar is strictly **wider** — it
accepts ``"7h"``, ``"0"``, ``"0730"``, ``"07:30:00.5"``. Anything the gate admits and the
engine drops becomes a stop emitted with a **null headway**, which silently reads as "no
frequent service".

Two consequences, both load-bearing:

1. **Window bounds are validated with the ENGINE's parser** (``TimeOfDayWindow`` in
   ``gtfs_vocab``), never with pandas. Do not "simplify" that to reuse this module's.
2. **Feed times that only the gate can read are reported, not silently kept** — see
   ``engine_unparseable_times``. The stop is retained (it exists, and its frequency is
   genuinely unknown), but the preflight warns and the loader logs.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from ghsci.loaders.taxonomies.gtfs_vocab import DAYS_OF_WEEK, DayOfWeek


def weekday_column(d: date) -> str:
    """The GTFS ``calendar.txt`` weekday column for ``d``.

    Locale-independent by construction — NOT ``d.strftime("%A").lower()``, which
    localizes (a German locale would yield ``"montag"`` and silently match no
    column)."""
    return DAYS_OF_WEEK[d.weekday()]


def analysis_dates_in_range(
    representative_date: str,
    date_range: tuple[str, str] | None,
    service_days: tuple[DayOfWeek, ...],
) -> list[str]:
    """The ``YYYYMMDD`` dates a headway reduction covers.

    ``[representative_date]`` unless ``date_range`` is set, in which case every date in
    ``[start, end)`` falling on a ``service_days`` day. End-exclusive + day-filtered
    mirror v0 ``get_hlc_stop_frequency``'s ``'{start}' <= date < '{end}'`` query and its
    ``dow`` argument.

    Lives here, beside the other shared primitives, because the **loader** and the
    **settings preflight** must enumerate the same dates: a preflight that checked a
    different set would green-light a ``date_range`` that lands entirely outside the
    feed's calendar, and the apply would then emit zero stops with no error at all.

    Raises ``ValueError`` on a malformed or backwards range, so callers fail at
    param-validation time rather than silently reducing over nothing."""
    if date_range is None:
        return [representative_date]
    try:
        start, end = (datetime.strptime(d, "%Y%m%d").date() for d in date_range)
    except ValueError as exc:
        raise ValueError(
            f"date_range must be two 'YYYYMMDD' dates; got {date_range!r}"
        ) from exc
    if end <= start:
        raise ValueError(
            f"date_range {date_range!r} runs backwards: end ({date_range[1]}) must be "
            f"after start ({date_range[0]}). It is END-EXCLUSIVE — "
            "('20230405', '20230605') covers 5 April up to but not including 5 June."
        )
    return [
        d.strftime("%Y%m%d")
        for i in range((end - start).days)
        if weekday_column(d := start + timedelta(days=i)) in service_days
    ]


def _is_blank(series: pd.Series) -> pd.Series:
    """True where a cell is NaN OR an empty/whitespace string — covers both the
    preflight's raw-CSV blanks (``""``) and gtfs-kit's normalized ``NaN``."""
    return series.isna() | series.astype(str).str.strip().eq("")


def direction_ids_complete(trips: pd.DataFrame) -> bool:
    """Whether **EVERY** trip in ``trips`` carries a ``direction_id`` — the precondition
    for splitting headways by direction.

    **Every**, not *any*. gtfs-kit's ``compute_stop_stats(split_directions=True)`` does
    ``f.loc[lambda x: x.direction_id.notnull()]``: it **DISCARDS** null-direction trips
    rather than pooling them. So on a partially-populated feed — routine, in merged
    multi-operator feeds and on loop routes — an *any* rule throws away every trip on the
    routes that left the field blank, and a stop served only by those vanishes from the
    output entirely. Measured on a two-route fixture with identical 30-minute service: the
    blank-direction route's stop **disappeared**. Losing the split costs methodology;
    keeping it on a partial feed costs DATA.

    **The single source for that rule.** The loader (gtfs-kit ``feed``, int/NaN dtypes) and
    the settings preflight (raw CSV tables, every column a string) both decide it, and they
    MUST agree: a preflight that says "Direction split: Available" for a feed the loader
    then pools reports a methodology the run did not use. They drifted exactly that way
    once — preflight on *any*, loader on *every* — which is the whole reason this module
    exists. ``_is_blank`` is dtype-agnostic, so one predicate serves both."""
    if "direction_id" not in trips.columns:
        return False
    return not bool(_is_blank(trips["direction_id"]).any())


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


def engine_unparseable_times(stop_times: pd.DataFrame) -> int:
    """How many ``stop_times`` rows carry a departure time the HEADWAY ENGINE cannot read.

    The served-stops gate parses feed times with ``pd.to_timedelta``; the headway engine
    (gtfs-kit's ``compute_stop_stats``) parses them with ``timestr_to_seconds``
    (``int(HH):int(MM):int(SS)``). Pandas' grammar is **wider**, so a row like ``"0730"``
    or ``"07:30:00.5"`` is ADMITTED by the gate and DROPPED by the engine — a stop served
    only by such trips is emitted with a **null headway** and silently reads as "no
    frequent service".

    We deliberately keep such a stop rather than dropping it: it genuinely exists (it
    belongs in ``pt_gtfs_any``) and its frequency is genuinely unknown. Enforcing the
    invariant by dropping it would destroy real data to tidy a bookkeeping mismatch.

    What is NOT acceptable is the silence. Call this after the arrival/departure fill;
    the preflight raises it as a warning and the loader logs it, so an operator with a
    non-conformant feed learns why some stops have no frequency. ~0.05s over 150k rows."""
    from gtfs_kit.helpers import timestr_to_seconds

    if stop_times.empty or "departure_time" not in stop_times.columns:
        return 0
    dep = stop_times["departure_time"]
    present = ~_is_blank(dep)
    return int((present & dep.map(timestr_to_seconds).isna()).sum())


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
    whose effective time falls in the window — **``[start, end]``, both ends inclusive.**

    This function is the served-stops **gate**. It must agree with the headway **engine**
    (gtfs-kit's ``compute_stop_stats``): anything the gate admits and the engine drops
    becomes a stop with a NULL headway; anything the gate drops and the engine keeps is an
    under-counted stop. Two rules follow, and BOTH were got wrong here before:

    1. **The end bound is INCLUSIVE.** gtfs-kit filters ``headway_start <= t <=
       headway_end`` (``gtfs_kit/stops.py``). An exclusive ``< end`` silently dropped every
       departure landing exactly on the bound — 192 rows across **139 of the 788 stops
       (18%)** on the shipped Las Palmas example, whose window ends at ``19:00:00``. A stop
       whose ONLY in-window departure sits on the bound was dropped from ``served_stops``
       entirely, and the preflight (which shares this function) then falsely reported "No
       trips run inside the analysis window".
    2. **The bounds are parsed with the ENGINE's parser** (``timestr_to_seconds``), not
       ``pd.to_timedelta``. Pandas differs in BOTH directions: it accepts ``"7h"`` /
       ``"0730"`` (which the engine drops → null headways) and it rejects values ``int()``
       takes (``"19:00:-30"`` → ``ValueError``, crashing the gate on a bound the validator
       had accepted).

    A cross-midnight window uses GTFS >24h notation (22:00→30:00, as ``weekday_night``
    does), never a wrap — ``TimeOfDayWindow`` rejects a wrap, and a wrapped band matches
    nothing here exactly as it matches nothing in the engine.

    Feed times stay on pandas (``_effective_seconds``): they are DATA, not bounds, and a
    value only pandas can read is REPORTED by ``engine_unparseable_times`` rather than
    silently dropped (dropping it would lose a real stop from ``pt_gtfs_any``)."""
    from gtfs_kit.helpers import timestr_to_seconds

    if not active_trip_ids or stop_times.empty:
        return stop_times.iloc[0:0].copy()
    st = stop_times[stop_times["trip_id"].astype(str).isin(active_trip_ids)].copy()
    if st.empty:
        return st
    secs = _effective_seconds(st)
    # float(): timestr_to_seconds is untyped (int | nan). An unparseable bound becomes
    # NaN, every comparison is False, and the window matches nothing — the same answer
    # the engine gives, which is the point.
    start_s = float(timestr_to_seconds(start_hhmmss))
    end_s = float(timestr_to_seconds(end_hhmmss))
    in_win = (secs >= start_s) & (secs <= end_s)
    return st[in_win.fillna(False)]


__all__ = [
    "active_service_ids",
    "analysis_dates_in_range",
    "direction_ids_complete",
    "engine_unparseable_times",
    "fill_arrival_departure",
    "in_window_stop_times",
    "weekday_column",
]
