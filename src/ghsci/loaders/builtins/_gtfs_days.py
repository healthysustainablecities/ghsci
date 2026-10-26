"""The days a GTFS analysis measures when the project leaves them to ghsci.

Legacy GHSCI asks for the dates in each region's configuration and recommends a
late-spring window, 5 April to 5 June in the northern hemisphere and 8 October
to 5 December in the southern, avoiding school holidays. ghsci picks them from
the timetables themselves: the Monday-start week nearest the middle of that
window (5 May or 6 November of the study year) in which every analysed day runs
in every feed, at no less than 0.8 of that weekday's usual number of trips
(which leaves out holidays and dates an operator cut). Ties go to the earlier
week. When the feeds share no such week, each feed gets its own; a feed with no
such week gets its nearest single day.
"""

from __future__ import annotations

import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NamedTuple

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
from pydantic import BaseModel, ConfigDict

from ghsci.loaders.taxonomies.gtfs_vocab import DAYS_OF_WEEK, DayOfWeek, base_route_type

REDUCED = 0.8
"""A date with fewer trips than this share of its weekday's usual is reduced."""
USUAL_QUANTILE = 0.9
"""A weekday's usual trips: this quantile of its served dates in the window."""
HORIZON_DAYS = 2 * 366
"""How far from the anchor (clamped into the feed's dates) a profile counts."""
MAX_CALENDAR_DAYS = 200 * 366
"""The longest span of dates a feed's calendar may cover (a real one: a few
years; the bundled Las Palmas feed: 20)."""
MAX_EXCEPTION_STEPS = 5_000_000
"""The most extra (calendar row, exception) comparisons a profile makes for
services with more than one calendar row (GTFS allows one): a crafted feed is
refused, not walked."""
EARLIEST, LATEST = date(1900, 1, 1), date(2199, 12, 31)
"""The dates a calendar is read within (a study year is 1900-2100). A row is cut to
them, so one from year 1 to 9999 runs on each of them, and a date outside them has
no service: a calendar in year 1 overflowed the day pick's date arithmetic."""


class FeedDates(BaseModel):
    """One feed's days: a single date, or a week averaged over its analysed days."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    representative_date: str
    date_range: tuple[str, str] | None = None


class Pick(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["week", "per_feed"]
    shared: FeedDates | None
    """The week every feed is measured in (``kind == "week"``)."""
    per_feed: list[FeedDates | None] | None
    """One entry per profile, in order (``kind == "per_feed"``); ``None`` for a
    feed with no service on any analysed day."""


class RouteFilter(NamedTuple):
    """The routes a run measures: the project's ``route_types`` and ``agency_ids``,
    and under a legacy headway model legacy's ten modes when it names none. The
    loader cuts the feed with it and the day pick counts trips with it, so the
    days are judged on the service the run measures."""

    route_types: frozenset[int] | None = None
    agency_ids: frozenset[str] | None = None
    base_mode: bool = False
    """An extended route type (100-1700) is read as its base mode (``v1``)."""

    @classmethod
    def of(
        cls,
        *,
        route_types: Iterable[int] | None,
        agency_ids: Iterable[str] | None,
        headway_model: str,
        extended_route_types: str,
    ) -> RouteFilter:
        from ghsci.loaders.builtins._gtfs_legacy_headway import LEGACY_MODE_ROUTE_TYPES

        if route_types is None and headway_model != "gtfs_kit":
            route_types = LEGACY_MODE_ROUTE_TYPES
        return cls(
            None if route_types is None else frozenset(route_types),
            None if agency_ids is None else frozenset(agency_ids),
            extended_route_types == "base_mode",
        )

    @property
    def keeps_all(self) -> bool:
        return self.route_types is None and self.agency_ids is None

    def key(self) -> str:
        """The filter as a cache-key part; empty when every route is kept."""
        if self.keeps_all:
            return ""
        return repr(
            (
                None if self.route_types is None else sorted(self.route_types),
                None if self.agency_ids is None else sorted(self.agency_ids),
                self.base_mode,
            )
        )

    def route_ids(
        self, routes: Iterable[tuple[Any, Any, Any]], agencies: list[Any]
    ) -> set[str]:
        """The ids of ``routes`` (``route_id``, ``route_type``, ``agency_id``) kept.

        A route with no ``agency_id`` (GTFS allows it with one agency) is run by the
        one agency of ``agency.txt`` (``agencies``: its ids). With an agency filter
        and no such agency, the operator of the route is unknown and the filter
        cannot be applied: refused (``GtfsAgencyUnknown``)."""
        named = [a for a in agencies if isinstance(a, str) and a.strip()]
        sole = named[0].strip() if len(named) == 1 and len(agencies) == 1 else None
        kept = set()
        for route_id, route_type, agency_id in routes:
            if self.route_types is not None:
                try:
                    kind: int | None = int(route_type)
                except (TypeError, ValueError):
                    kind = None
                if kind is not None and self.base_mode:
                    kind = base_route_type(kind)
                if kind not in self.route_types:
                    continue
            if self.agency_ids is not None:
                operator = agency_id.strip() if isinstance(agency_id, str) else ""
                if not operator:
                    if sole is None:
                        from ghsci.loaders.builtins.gtfs import GtfsAgencyUnknown

                        raise GtfsAgencyUnknown(
                            "The timetable's routes do not say which operator runs "
                            "them, and it lists other than one operator, so the "
                            "operator filter (agency_ids) cannot be applied. Remove "
                            "the filter, or use a timetable that names its operators."
                        )
                    operator = sole
                if operator not in self.agency_ids:
                    continue
            kept.add(str(route_id))
        return kept


EVERY_ROUTE = RouteFilter()


def anchor(year: int, latitude: float) -> date:
    """The middle of legacy's seasonal window in ``year``."""
    return date(year, 5, 5) if latitude >= 0 else date(year, 11, 6)


def feed_profile(
    path: Path, around: date | None = None, routes: RouteFilter = EVERY_ROUTE
) -> dict[date, int]:
    """:func:`service_profile` of a local feed, checked first; for a zip of feeds
    (``gtfs_parts``), the trips of all of them."""
    from ghsci.loaders.builtins._gtfs_fetch import check_feed_zip, gtfs_parts

    check_feed_zip(path)
    total: Counter[date] = Counter()
    with gtfs_parts(path) as parts:
        for part in parts:
            with zipfile.ZipFile(part) as zf:
                total.update(service_profile(zf, around, routes=routes))
    return dict(total)


def service_profile(
    zf: zipfile.ZipFile,
    around: date | None = None,
    *,
    routes: RouteFilter = EVERY_ROUTE,
) -> dict[date, int]:
    """Trips running on each date, from ``calendar.txt``, ``calendar_dates.txt``
    and the number of trips of each ``service_id`` in ``trips.txt``. Only dates
    with service are present, all within ``EARLIEST``-``LATEST``. Works on a
    range-read zip: the three members are streamed, ``stop_times`` is never opened.

    With ``around`` (the anchor of the day pick), only the dates within
    ``HORIZON_DAYS`` of it, clamped into the feed's own dates, are counted: a
    calendar row to 2099 (or a crafted one from year 1 to 9999) costs the same
    as a year's, as OpenTripPlanner bounds the service it loads."""
    from ghsci.loaders.builtins._gtfs_fetch import GtfsFeedRefused
    from ghsci.loaders.builtins._gtfs_slim import _batches

    steps = 0

    def walk(n: int) -> None:
        nonlocal steps
        steps += n
        if steps > MAX_EXCEPTION_STEPS:
            raise GtfsFeedRefused(
                "This GTFS file's calendars are larger than any real feed's."
            )

    names = {info.filename.rsplit("/", 1)[-1]: info for info in zf.infolist()}
    trips: Counter[str] = Counter()
    if "trips.txt" in names:
        # Without routes.txt (which GTFS requires) no route can be told apart.
        keep = (
            None
            if routes.keeps_all or "routes.txt" not in names
            else pa.array(sorted(_kept_routes(zf, names, routes)), pa.string())
        )
        read = ("service_id",) if keep is None else ("route_id", "service_id")
        for batch in _batches(zf, names["trips.txt"], read):
            if keep is not None:
                batch = batch.filter(pc.is_in(batch.column("route_id"), value_set=keep))
            for row in batch.column("service_id").value_counts().to_pylist():
                trips[row["values"]] += row["counts"]

    profile: Counter[date] = Counter()
    weekly: dict[str, list[tuple[date, date, list[bool]]]] = defaultdict(list)
    rows: list[tuple[date, date, list[bool], int]] = []
    if "calendar.txt" in names:
        columns = ("service_id", *DAYS_OF_WEEK, "start_date", "end_date")
        for batch in _batches(zf, names["calendar.txt"], columns):
            for row in batch.to_pylist():
                start, end = _date(row["start_date"]), _date(row["end_date"])
                if start is None or end is None:
                    continue
                start, end = max(start, EARLIEST), min(end, LATEST)
                flags = [row[day].strip() == "1" for day in DAYS_OF_WEEK]
                weekly[row["service_id"]].append((start, end, flags))
                if start <= end and trips[row["service_id"]]:
                    rows.append((start, end, flags, trips[row["service_id"]]))
    horizon = _horizon(zf, names, rows, around) if around is not None else None
    if horizon is not None:
        low, high = horizon
        rows = [
            (max(start, low), min(end, high), flags, n)
            for start, end, flags, n in rows
            if start <= high and end >= low
        ]
    profile.update(_weekly_trips(rows))

    if "calendar_dates.txt" in names:
        seen: set[tuple[str, str]] = set()
        columns = ("service_id", "date", "exception_type")
        for batch in _batches(zf, names["calendar_dates.txt"], columns):
            for sid, text, kind in zip(
                *(batch.column(c).to_pylist() for c in columns), strict=True
            ):
                when = _date(text)
                if (
                    when is None
                    or not EARLIEST <= when <= LATEST
                    or (sid, text) in seen
                ):
                    continue
                if horizon is not None and not horizon[0] <= when <= horizon[1]:
                    continue
                seen.add((sid, text))
                # GTFS gives a service one calendar row; each more is a step.
                walk(max(0, len(weekly.get(sid, ())) - 1))
                on = any(
                    s <= when <= e and f[when.weekday()]
                    for s, e, f in weekly.get(sid, ())
                )
                if kind.strip() == "2" and on:
                    profile[when] -= trips[sid]
                elif kind.strip() == "1" and not on:
                    profile[when] += trips[sid]
    return {day: n for day, n in profile.items() if n > 0}


def _kept_routes(
    zf: zipfile.ZipFile, names: dict[str, zipfile.ZipInfo], routes: RouteFilter
) -> set[str]:
    """:meth:`RouteFilter.route_ids` of a zip's ``routes.txt`` and ``agency.txt``."""
    from ghsci.loaders.builtins._gtfs_slim import _batches, _header

    def column(name: str, field: str) -> list[Any]:
        info = names.get(name)
        if info is None:
            return []
        if field not in (h.strip() for h in _header(zf, info)):
            rows = sum(len(b) for b in _batches(zf, info, ()))
            return [None] * rows
        return [
            v for b in _batches(zf, info, (field,)) for v in b.column(field).to_pylist()
        ]

    rows = zip(
        column("routes.txt", "route_id"),
        column("routes.txt", "route_type"),
        column("routes.txt", "agency_id"),
        strict=True,
    )
    return routes.route_ids(rows, column("agency.txt", "agency_id"))


def pick_days(
    profiles: list[dict[date, int]], days: tuple[DayOfWeek, ...], around: date
) -> Pick:
    """The week every feed runs in full on ``days``, nearest ``around``; else one
    per feed (see the module docstring)."""
    wanted = sorted(DAYS_OF_WEEK.index(d) for d in days)
    good = [_full_days(p) for p in profiles]
    week = _nearest_week(set.intersection(*good) if good else set(), wanted, around)
    if week is not None:
        return Pick(kind="week", shared=_week_dates(week, wanted), per_feed=None)
    per_feed: list[FeedDates | None] = []
    for days_ok in good:
        own = _nearest_week(days_ok, wanted, around)
        if own is not None:
            per_feed.append(_week_dates(own, wanted))
            continue
        single = [d for d in days_ok if d.weekday() in wanted]
        nearest = min(single, key=lambda d: (abs((d - around).days), d), default=None)
        per_feed.append(
            None if nearest is None else FeedDates(representative_date=_ymd(nearest))
        )
    return Pick(kind="per_feed", shared=None, per_feed=per_feed)


def _full_days(profile: dict[date, int]) -> set[date]:
    """The served dates that are not reduced: at least ``REDUCED`` of the usual
    trips of their weekday, where usual is the ``USUAL_QUANTILE`` of that
    weekday's served dates. Days with no service are not counted as usual, so a
    placeholder service to 2099, or a cut-back timetable longer than the full
    one, does not make a few trips usual. (A profile counts only the study's
    horizon: ``service_profile``.)"""
    served = {day: n for day, n in profile.items() if n > 0}
    by_weekday: dict[int, list[int]] = defaultdict(list)
    for day, n in served.items():
        by_weekday[day.weekday()].append(n)
    usual = {
        wd: float(np.quantile(counts, USUAL_QUANTILE))
        for wd, counts in by_weekday.items()
    }
    return {day for day, n in served.items() if n >= REDUCED * usual[day.weekday()]}


def _nearest_week(ok: set[date], wanted: list[int], around: date) -> date | None:
    """The Monday of the week nearest ``around`` whose ``wanted`` days are all in
    ``ok``. Of two weeks as near, the one whose analysed days come nearer
    ``around`` wins (a Friday anchor whose own week is reduced takes the next
    week, not the one before); then the earlier."""
    mondays = {d - timedelta(days=d.weekday()) for d in ok}
    full = [m for m in mondays if all(m + timedelta(days=wd) in ok for wd in wanted)]
    target = around - timedelta(days=around.weekday())
    return min(
        full,
        key=lambda m: (
            abs((m - target).days),
            min(abs((m + timedelta(days=wd) - around).days) for wd in wanted),
            m,
        ),
        default=None,
    )


def _week_dates(monday: date, wanted: list[int]) -> FeedDates:
    return FeedDates(
        representative_date=_ymd(monday + timedelta(days=wanted[0])),
        date_range=(_ymd(monday), _ymd(monday + timedelta(days=7))),
    )


def _horizon(
    zf: zipfile.ZipFile,
    names: dict[str, zipfile.ZipInfo],
    rows: list[tuple[date, date, list[bool], int]],
    around: date,
) -> tuple[date, date]:
    """``HORIZON_DAYS`` either side of ``around`` clamped into the feed's dates
    (its calendar rows; for a feed of calendar_dates only, their first and last),
    and into ``EARLIEST``-``LATEST``."""
    import pyarrow.compute as pc

    from ghsci.loaders.builtins._gtfs_slim import _batches

    if rows:
        first, last = min(r[0] for r in rows), max(r[1] for r in rows)
    else:
        found: list[date] = []
        if "calendar_dates.txt" in names:
            for batch in _batches(zf, names["calendar_dates.txt"], ("date",)):
                bounds = pc.min_max(batch.column("date"))
                found += [
                    d
                    for d in (_date(str(bounds["min"])), _date(str(bounds["max"])))
                    if d is not None
                ]
        if not found:
            return around, around
        first, last = min(found), max(found)
    centre = min(max(around, first), last)
    centre = min(max(centre, EARLIEST), LATEST)
    span = timedelta(days=HORIZON_DAYS)
    return centre - span, centre + span


def _weekly_trips(rows: list[tuple[date, date, list[bool], int]]) -> dict[date, int]:
    """The trips of every calendar row ``(start, end, weekdays, trips)`` on each
    date it runs, summed: one difference array per weekday, so a row costs the
    same whatever its span."""
    import numpy as np

    from ghsci.loaders.builtins._gtfs_fetch import GtfsFeedRefused

    if not rows:
        return {}
    first = min(r[0] for r in rows)
    span = (max(r[1] for r in rows) - first).days + 1
    if span > MAX_CALENDAR_DAYS:
        raise GtfsFeedRefused(
            "This GTFS file's calendars cover more years than any real feed."
        )
    change = np.zeros((7, span + 1), dtype=np.int64)
    for start, end, flags, n in rows:
        a, b = (start - first).days, (end - first).days + 1
        for weekday, runs in enumerate(flags):
            if runs:
                change[weekday, a] += n
                change[weekday, b] -= n
    running = np.cumsum(change, axis=1)[:, :span]
    offsets = np.arange(span)
    per_day = running[(first.weekday() + offsets) % 7, offsets]
    return {
        first + timedelta(days=int(i)): int(per_day[i]) for i in np.flatnonzero(per_day)
    }


def _date(text: str) -> date | None:
    try:
        return datetime.strptime(text.strip(), "%Y%m%d").date()
    except ValueError:
        return None


def _ymd(day: date) -> str:
    return day.strftime("%Y%m%d")


def days_of_entries(entries: list[dict[str, Any]], target_year: int) -> dict[str, Any]:
    """The days of the GTFS loader. Entries that all state the same days share
    them, as before; entries with different days keep their own (``feed_dates``,
    keyed by the feed's path, or ``fetch:{provider}:{feed_id}`` until it is
    downloaded); entries that state none get days picked from their timetables
    around the target year (``auto_days_year``). One feed listed twice with
    different days (or days and none) is refused."""
    from ghsci.loaders.builtins._gtfs_fetch import GtfsFetchSpec, fetch_key
    from ghsci.storage.errors import UnresolvableConfigError

    def days(entry: dict[str, Any]) -> FeedDates | None:
        if not entry.get("representative_date"):
            if entry.get("date_range"):
                raise UnresolvableConfigError(
                    "A GTFS date_range needs its representative_date (a date "
                    "inside it on an analysed day); without one the range would "
                    "be dropped and the days picked from the timetables instead.",
                    context={"error_code": "gtfs_service_day_invalid"},
                )
            return None
        return FeedDates(
            representative_date=entry["representative_date"],
            date_range=entry.get("date_range"),
        )

    def key(entry: dict[str, Any]) -> str:
        if entry.get("source_path"):
            return str(entry["source_path"])
        return fetch_key(GtfsFetchSpec.model_validate(entry["fetch"]))

    stated = [days(entry) for entry in entries]
    # One feed (one upload, one catalogue feed and copy) listed twice is read once:
    # on which days is the project's to say.
    first: dict[str, FeedDates | None] = {}
    for entry, d in zip(entries, stated, strict=True):
        if (entry.get("source_path") or entry.get("fetch")) and first.setdefault(
            key(entry), d
        ) != d:
            raise UnresolvableConfigError(
                "The same timetable is added twice, with different days. Remove "
                "one of them in the public transport settings.",
                context={"error_code": "gtfs_service_day_invalid"},
            )
    if stated and stated[0] is not None and all(d == stated[0] for d in stated):
        return {
            name: value
            for name, value in entries[0].items()
            if name in ("representative_date", "date_range") and value is not None
        }
    own = {
        key(entry): d.model_dump(mode="json")
        for entry, d in zip(entries, stated, strict=True)
        if d is not None
    }
    return {
        **({"feed_dates": own} if own else {}),
        **({"auto_days_year": target_year} if None in stated else {}),
    }
