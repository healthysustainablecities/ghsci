"""``GtfsLoader`` — derives per-stop headway features from operator-
supplied GTFS feeds (M9).

Per ``docs/architecture/M9_PLAN.md`` (research-validated): the GTFS
configuration surface is small enough that NO Layer 2 YAML cascade
is needed — operator overrides land on ``GtfsLoaderParams``
directly. Layer 1 vocabularies (TCQSM time-window buckets, GTFS-spec
route_types) are pinned in ``ghsci.loaders.taxonomies.gtfs_vocab``. That
vocabulary holds STANDARDS only: a window TCQSM does not name is stated as an
explicit band in the project's own config, never added to the shared taxonomy.

(M9_PLAN is a frozen milestone record and still describes a ``threshold_class`` /
``NACTOFrequencyClass`` knob. It was deleted: the loader emits every stop and
applies no frequency cutoff — see below.)

Workflow (linear, no cascade):
1. Read each operator-supplied GTFS .zip via ``gtfs_kit.read_feed``.
2. ``compute_stop_stats(dates=analysis_dates(params), headway_start,
   headway_end, split_directions=...)`` — gtfs-kit replaces ~240 LOC
   of legacy custom headway math. ``analysis_dates`` is
   ``[representative_date]`` by default, or every ``service_days`` date
   in ``date_range`` when set (the published GHSCI v0 temporal
   reduction); multi-date runs then average the per-date headways per
   stop. The temporal reduction is three orthogonal knobs —
   ``time_window`` (which hours), ``date_range`` (which dates),
   ``service_days`` (which weekdays) — each an open value space, none
   a closed enum.
3. When ``split_directions=True`` (the v2 default), aggregate to
   one row per stop by taking the MIN of per-direction mean_headway
   (Conveyal R5 / OpenTripPlanner convention). Legacy GHSCI does the same:
   it splits by direction and keeps the lowest, so ``legacy_no_direction_split=True``
   (pool the directions) moves AWAY from it. What differs from legacy is how a day's
   headway is worked out, not the reduction across directions: see ``headway_model``.
4. Multi-feed: namespace ``stop_id`` as ``{feed_id}:{stop_id}`` and
   concat. R5/OTP convention. No spatial-proximity merge; the
   indicator's 400m buffer naturally unions nearby stops.
5. Emit one ``pt_stop`` point feature per stop with
   ``attributes_json`` carrying full provenance (headway_min,
   route_types observed at this stop, agency_ids, feed_id,
   time_window, interpolated, ...).

EVERY stop is emitted, with its measured ``headway_min``. This loader applies no
frequency cutoff: ``sp_distance_pt_gtfs_any_m`` needs all stops, and the producers that
DO gate on frequency (``sp_distance_pt_gtfs_freq_{20,30}_m``) carry their own
slug-encoded threshold. Measuring the headway is this loader's job; classifying it
is the consumer's.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

import shapely.geometry
import shapely.wkb
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from shapely.geometry.base import BaseGeometry

from ghsci.cache.sources import SourceCatalog, source_catalog_for
from ghsci.domain import SourceUpdateMode
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins._gtfs_calendar import (
    active_service_ids,
    analysis_dates_in_range,
    direction_ids_complete,
    engine_unparseable_times,
    feed_time_seconds,
    fill_arrival_departure,
    in_window_stop_times,
    weekday_column,
)
from ghsci.loaders.builtins._gtfs_days import FeedDates, RouteFilter
from ghsci.loaders.builtins._gtfs_legacy_headway import legacy_stop_stats
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.taxonomies.gtfs_vocab import (
    DayOfWeek,
    RouteType,
    TimeWindow,
    resolve_service_days,
    time_window_to_hhmm,
    time_window_to_json,
)
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    ExternalFileReport,
    LoaderContext,
    ResolvedSource,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

if TYPE_CHECKING:
    from ghsci.loaders.builtins._gtfs_fetch import GtfsFetchSpec

_LOG = logging.getLogger("ghsci.loaders.gtfs")

# ---------------------------------------------------------------------
# Loader params + expectations.
# ---------------------------------------------------------------------


def _owner_slot(
    catalog: SourceCatalog,
    project_id: str,
    selector: str,
    pinned_sha256: str | None,
    *,
    find_pin: bool,
) -> tuple[str | None, str | None]:
    """The cache slot of this owner's copy of a link and the copy it pins:
    no slot of its own (the shared one) unless another owner's project pins the
    link. ``find_pin`` (the loader, which is not given the pins) reads this
    project's pin from the catalog."""
    from ghsci.loaders.builtins._gtfs_fetch import link_cache_scope

    every = catalog.list_pins_of_source("gtfs", selector)
    mine = catalog.list_pins_of_source("gtfs", selector, owner_of=project_id)
    if len(every) == len(mine):
        return None, pinned_sha256
    if find_pin:
        pinned_sha256 = next(
            (p.identity_sha256 for p in mine if p.project_id == project_id), None
        )
    return link_cache_scope(catalog.project_owner(project_id)), pinned_sha256


class GtfsLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: str
    """Pre-registered ``feature_type.id`` for ``pt_stop``
    (``geometry_family="point"``)."""

    region_record_ref: str = "project_region"

    feed_paths: list[str] = []
    """Local GTFS .zip paths (uploads). Multi-feed regions (e.g. Hong
    Kong = MTR + KMB + Citybus) merge here at the feature level
    via stop_id namespacing — NOT spatial proximity matching. May be
    empty when every feed is fetched (see ``fetch_feeds``);
    ``resolve_runtime_params`` downloads those and appends their local
    paths here before the runner names their sources."""

    fetch_feeds: list[dict[str, Any]] = []
    """Mode B: per-feed ``GtfsFetchSpec`` dicts (provider + feed_id +
    download_url) selected from an aggregator. ``resolve_runtime_params``
    downloads each into ``fetch_cache_dir`` and appends to ``feed_paths``."""

    transitland_api_key: str | None = None
    """Transitland API key — injected by the resolver from
    ``DeploymentConfig.gtfs.transitland_api_key`` (the single config source).
    Required only to fetch Transitland feeds (Mobility Database needs none)."""

    fetched_paths: list[str] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    """The downloads of ``fetch_feeds``, in their order, as appended to
    ``feed_paths`` by ``resolve_runtime_params``: which copy of each feed is
    read, for its pin (``resolve_source_with_context``)."""

    link_project_id: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    """The project whose run reads the links: whose owner's copy of a link it
    is (``_owner_slot``). Injected by the resolver when a feed is a link. Which
    slot a link is read from, not which copy (the pin's to say):
    ``_EXECUTION_ONLY_PARAMS``."""

    link_queries: dict[str, str] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    """The kept query string (its key) of each pasted link that has one, by
    ``feed_id`` — injected by the resolver from the project's sealed store
    (``ghsci.launch.gtfs_link_keys``), never from the config, whose links have
    none. A credential like ``transitland_api_key``: out of the reuse key and the
    stored run (``_SECRET_PARAMS``)."""

    fetch_link_deadline_s: float | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    """How long a pasted link's download may take in all — injected by the
    resolver from ``DeploymentConfig.gtfs.link_download_deadline_s`` when a feed
    is a link. How the file is read, not which (``_EXECUTION_ONLY_PARAMS``)."""

    fetch_cache_dir: str | None = None
    """Cross-project cache root for fetched feeds — injected by the
    resolver from ``DeploymentConfig.cache.dir_for("gtfs")``. Required
    when ``fetch_feeds`` is non-empty."""

    fetch_cache_catalog_path: str | None = None
    """Resolver-injected shared Tier-1 artifact catalog (SQLite) path, so
    fetched feed zips land as leased, budgeted artifacts (same discipline as
    the OSM extract and the population raster). Declared because ``derive``
    re-validates ``ctx.params`` under ``extra="forbid"``."""

    fetch_cache_enabled: bool = True
    """Resolver-injected mirror of ``DeploymentConfig.cache.enabled`` for the
    fetch path, which runs before ``LoaderContext`` exists."""

    representative_date: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    """``YYYYMMDD`` date used for the headway computation. ``None`` when ghsci
    picks the days (``auto_days_year``) or every feed has its own
    (``feed_dates``). If no stop in the study area is served on the analysed
    dates the loader fails loud (``GtfsNoStopsInArea``) rather than using others.

    Set whenever ``date_range`` is: it is the date each stop record names, and
    the cross-field validators bind it to the analysed service days. (The
    direction-split probe is NOT single-date — it spans every analysis date; see
    ``_feed_has_usable_direction_ids_across``.)"""

    date_range: tuple[str, str] | None = None
    """Optional ``(start, end)`` ``YYYYMMDD`` window, **end-exclusive**. When
    set, the per-stop headway is the MEAN of the per-date headways across every
    service date in the window (see ``service_days``), instead of the single-date
    reading on ``representative_date``.

    This is the published GHSCI v0 temporal reduction: ``get_hlc_stop_frequency``
    (v0 ``_gtfs_utils.py``) enumerates the dates in the region config's
    ``start_date_mmdd``…``end_date_mmdd`` range, derives a headway per
    ``(stop, direction, date)``, then averages across dates. ``None`` (default)
    keeps the single representative-day reduction, which is the cheaper modern
    choice and adequate for feeds with a stable weekday timetable.

    NOTE: this governs WHICH DATES are reduced, not HOW a single date's headway
    is derived — gtfs-kit computes the mean gap between consecutive departures,
    where v0 computed ``round(window_minutes / departures)`` (see ``headway_model``).
    Nor does it change the across-direction reduction (see
    ``legacy_no_direction_split``)."""

    time_window: TimeWindow = "weekday_am_peak"
    """The time-of-day band the headway is measured within: a named TCQSM bucket
    (``weekday_am_peak`` = 07:00–10:00, this loader's default) **or** an explicit
    ``{"start": "06:30:00", "end": "20:00:00"}`` band for anything TCQSM does not
    name. A band crossing midnight uses GTFS >24h notation (``22:00:00`` →
    ``30:00:00``); a wrap-around is rejected — see ``TimeOfDayWindow``.

    A project that sets none is given its methodology's by the resolver
    (``gtfs_default_time_window``: 07:00–19:00 under ``legacy_v4_16``, legacy GHSCI's
    ``analysis_period``); a window the project sets is used as set."""

    service_days: tuple[DayOfWeek, ...] | None = None
    """Which days of the week the ``date_range`` reduction counts.

    ``None`` (default) = **the days the ``time_window`` implies.** A TCQSM bucket
    is day-scoped by construction, so the day comes from the standard:
    ``saturday_daytime`` → Saturday, ``weekday_*`` → Mon–Fri. An explicit band
    names no day and defaults to Mon–Fri (the standard service-frequency
    convention, and v0's ``dow=['monday'…'friday']``).

    Deriving the default from the window is what stops
    ``time_window="saturday_daytime"`` from silently measuring **weekday** service
    — the failure this field was added to fix. Set it explicitly to override (e.g.
    an all-week average, or a custom band measured on Sundays)."""

    # NO frequency-threshold param. This loader emits EVERY stop with its
    # ``headway_min``; the cutoff belongs to whoever consumes it. See the note in
    # ``taxonomies/gtfs_vocab`` for why the old ``threshold_class`` was a no-op.

    route_types: list[RouteType] | None = None
    """Filter trips to these GTFS route_type codes. ``None`` (default) applies no
    filter; under the legacy ``headway_model`` it means the 10 standard types
    (0/1/2/3/4/5/6/7/11/12), the only ones legacy has a mode for."""

    agency_ids: list[str] | None = None
    """Filter trips to these agency_ids. ``None`` (default) keeps
    all agencies in each feed."""

    interpolate_stop_times: bool = False
    """When ``True``, fill nulls in ``stop_times.arrival_time`` /
    ``departure_time`` via gtfs-kit's native interpolation
    (linear, per trip_id, between known timepoints in
    stop_sequence). Opt-in because clean post-2018 feeds shouldn't
    need it; older LATAM/SEA feeds typically do."""

    legacy_no_direction_split: bool = False
    """When ``True``, skip the per-direction split + min-across-
    directions aggregation and pool the directions. NOT legacy parity: legacy GHSCI
    splits by direction and keeps the lowest too (``groupby(['stop_id',
    'direction_id']).mean()`` then ``min``), so pooling counts a stop's two
    directions together and reports a shorter headway than legacy on a bidirectional
    route. The default ``False`` follows Conveyal R5 / OpenTripPlanner and legacy."""

    headway_model: Literal["gtfs_kit", "legacy", "legacy_corrected"] = Field(
        default="gtfs_kit",
        # Left out of every dump while it is the default, so the stored parameters and
        # the fingerprint of every project that does not ask for it stay as they were.
        exclude_if=lambda value: value == "gtfs_kit",
    )
    """How a stop's headway is worked out. ``"gtfs_kit"``: the mean gap between its
    consecutive departures in the window (a stop with one departure has none).
    ``"legacy"``: legacy GHSCI's counter, ``round(window_minutes / departures)`` per
    direction, mode and date, averaged over the dates and the lowest direction and mode
    kept (see ``_gtfs_legacy_headway``): the window excludes its end, a stop with one
    departure has the whole window, only the ten standard route types count, and a
    ``frequencies.txt`` entry replaces the count. ``"legacy_corrected"``: that counter with
    two rules that depend on how the feed is written put right: times are read as seconds
    (not compared as text, which loses every 07:00-09:59 departure of a feed that writes
    ``7:15:00``), and the last stop of a trip and a ``pickup_type`` of 1 are not departures;
    and the one it cannot put right made visible: a trip with no ``direction_id`` is still a
    group of its own (legacy's, and gtfs-kit's and ArcGIS's practice: no established tool
    infers the direction), so each stop with a counted departure from such a trip is stored
    with ``split_directions`` false and counted in a warning. The resolver sets it from
    ``gtfs_headway_model`` of the methodology."""

    coverage_model: Literal["stop", "reported_service"] = Field(
        default="stop", exclude_if=lambda value: value == "stop"
    )
    """How a stop's ``service_coverage`` (the share of the analysed days with a departure
    in the window) is measured. ``"stop"``: in either direction, over the dates inside the
    calendar span of the routes the filters keep, and 1.0 on a single analysed day.
    ``"reported_service"``: in the direction whose headway the stop reports (the lowest; of
    two as low, the better covered), over the dates inside the whole timetable's calendar
    span (a mode whose own calendar ends midweek is not running on the days after), and not
    measured on a single analysed day (``None``, with ``coverage_unmeasured``: one day's
    share says nothing of the others). It also stores ``coverage_basis_days``, the number of
    days the share is taken over. Measured for the ``gtfs_kit`` headway model; the legacy
    counters keep their own share. The resolver sets it from ``gtfs_coverage_model`` of the
    methodology."""

    extended_route_types: Literal["as_is", "base_mode"] = Field(
        default="as_is", exclude_if=lambda value: value == "as_is"
    )
    """How ``route_types`` reads an extended route type (100-1700, Google's HVT table,
    used by Swiss and German feeds). ``"as_is"``: as its own code, which no
    ``route_types`` value names, so a filter leaves it out. ``"base_mode"``: as its base
    mode (``gtfs_vocab.base_route_type``: 700 a bus, 900 a tram). The resolver sets it
    from ``gtfs_extended_route_types`` of the methodology, with a ``route_types`` filter
    only (without one every route counts in either reading)."""

    feed_dates: dict[str, FeedDates] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    """Days of single feeds, keyed by the feed's path in ``feed_paths`` (a fetched
    feed by ``fetch:{provider}:{feed_id}`` until ``resolve_runtime_params``
    downloads it). Used when the timetables share no week, so each is measured
    on its own days; a feed listed here ignores ``representative_date`` and
    ``date_range``."""

    auto_days_year: int | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    """Pick the days of the feeds that have none from their timetables, around
    the middle of legacy's seasonal window in this year (``_gtfs_days``).
    Resolver-owned: the project's target year when no GTFS entry states days.
    ``resolve_runtime_params`` writes the pick into ``representative_date`` and
    ``date_range`` (or ``feed_dates``), so it is stored with the run."""

    source_record_ref_prefix: str = "pt_stop"

    @model_validator(mode="after")
    def _days_are_set_or_picked(self) -> GtfsLoaderParams:
        if self.representative_date is None and self.date_range is not None:
            raise ValueError("date_range needs a representative_date")
        if (
            self.representative_date is None
            and self.auto_days_year is None
            and not self.feed_dates
        ):
            raise ValueError(
                "GTFS needs its days: a representative_date, feed_dates, or "
                "auto_days_year to pick them from the timetables"
            )
        return self

    @model_validator(mode="after")
    def _at_least_one_feed(self) -> GtfsLoaderParams:
        # A config is valid with uploaded feed_paths OR fetched feeds (the latter
        # become feed_paths after resolve_runtime_params). Both empty is rejected.
        if not self.feed_paths and not self.fetch_feeds:
            raise ValueError(
                "GtfsLoaderParams requires at least one feed "
                "(feed_paths for uploads or fetch_feeds for a service-fetched feed)"
            )
        return self

    @field_validator("representative_date")
    @classmethod
    def _yyyymmdd(cls, value: str | None) -> str | None:
        if value is None:
            return value
        # gtfs-kit consumes 'YYYYMMDD' (no separators); enforce shape
        # at param-time so a typo doesn't surface deep inside
        # compute_stop_stats.
        if len(value) != 8 or not value.isdigit():
            raise ValueError(
                f"representative_date must be 'YYYYMMDD' (8 digits); got {value!r}"
            )
        return value

    @model_validator(mode="after")
    def _coverage_model_has_its_headway_model(self) -> GtfsLoaderParams:
        if self.coverage_model != "stop" and self.headway_model != "gtfs_kit":
            raise ValueError(
                f"coverage_model {self.coverage_model!r} is measured for headway_model "
                f"'gtfs_kit' only, not {self.headway_model!r}: the legacy counters keep "
                "their own coverage."
            )
        return self

    @model_validator(mode="after")
    def _service_days_not_empty(self) -> GtfsLoaderParams:
        if self.service_days is not None and not self.service_days:
            raise ValueError(
                "service_days cannot be empty — the headway would average over no "
                "dates at all. Omit it to use the days the time_window implies."
            )
        return self

    @model_validator(mode="after")
    def _dates_fit_the_service_days(self) -> GtfsLoaderParams:
        # A Saturday analysis whose representative_date is a Wednesday names a day it
        # does not measure: bind the date to the analysed days rather than leaving the
        # coupling implicit. The same holds for each feed's own days.
        days = effective_service_days(self)
        for dates in _all_dates(self):
            _check_dates(dates, days)
        return self


def _all_dates(params: GtfsLoaderParams) -> list[FeedDates]:
    """Every set of days the params name: the shared ones and each feed's."""
    shared = (
        [
            FeedDates(
                representative_date=params.representative_date,
                date_range=params.date_range,
            )
        ]
        if params.representative_date is not None
        else []
    )
    return [*shared, *(params.feed_dates or {}).values()]


_MAX_RANGE_DAYS = 366


def _check_dates(dates: FeedDates, days: tuple[DayOfWeek, ...]) -> None:
    """A representative date on an analysed day, inside its range; a range of
    at most a year with one analysed day at least. Dates are 8 digits."""
    for text in (dates.representative_date, *(dates.date_range or ())):
        if not re.fullmatch(r"\d{8}", text):
            raise ValueError(f"{text!r} is not a YYYYMMDD date.")
    day = weekday_column(datetime.strptime(dates.representative_date, "%Y%m%d").date())
    if day not in days:
        raise ValueError(
            f"representative_date {dates.representative_date!r} is a {day}, which "
            f"is not among the service days being analysed ({', '.join(days)}). "
            "It must be a day the analysis actually covers — pick a date "
            "on one of those days, or set service_days explicitly."
        )
    if dates.date_range is None:
        return
    if not analysis_dates_in_range(dates.representative_date, dates.date_range, days):
        raise ValueError(
            f"date_range {dates.date_range!r} contains no {', '.join(days)} dates — "
            "the headway would average over nothing. Note it is END-EXCLUSIVE: "
            "('20230405', '20230605') covers 5 April up to but not including "
            "5 June."
        )
    start, end = dates.date_range
    if not start <= dates.representative_date < end:
        raise ValueError(
            f"representative_date {dates.representative_date!r} is outside "
            f"date_range {dates.date_range!r} (end-exclusive)."
        )
    span = datetime.strptime(end, "%Y%m%d") - datetime.strptime(start, "%Y%m%d")
    if span.days > _MAX_RANGE_DAYS:
        raise ValueError(
            f"date_range {dates.date_range!r} spans {span.days} days; a headway is "
            f"averaged over at most {_MAX_RANGE_DAYS}."
        )


def effective_service_days(params: GtfsLoaderParams) -> tuple[DayOfWeek, ...]:
    """The days the reduction actually counts. Thin adapter over the shared
    ``resolve_service_days``, which the settings page's days route also calls."""
    return resolve_service_days(params.time_window, params.service_days)


def analysis_dates(params: GtfsLoaderParams) -> list[str]:
    """The ``YYYYMMDD`` dates the per-stop headway is averaged over. Thin adapter over
    ``analysis_dates_in_range``."""
    if params.representative_date is None:
        raise ValueError("GTFS days are not picked yet (auto_days_year)")
    return analysis_dates_in_range(
        params.representative_date,
        params.date_range,
        effective_service_days(params),
    )


def _pick_days(params: dict[str, Any], upstreams: dict[str, Any]) -> dict[str, Any]:
    """Pick the days of the feeds that have none (``auto_days_year``) from their
    timetables, now that every feed is a local file. A shared week goes in
    ``representative_date`` / ``date_range`` (a feed in ``feed_dates`` keeps its
    own); otherwise each feed's goes in ``feed_dates``. A feed that runs on none
    of the analysed days gets none."""
    from ghsci.loaders.builtins._gtfs_days import anchor, feed_profile, pick_days

    explicit = dict(params.get("feed_dates") or {})
    auto = [path for path in params["feed_paths"] if path not in explicit]
    if not auto:
        return params
    bbox = (
        _upstreams.region_aoi_bbox(upstreams["region"], prefer_buffered=False)
        if "region" in upstreams
        else None
    )
    latitude = (bbox[1] + bbox[3]) / 2 if bbox else 0.0
    around = anchor(int(params["auto_days_year"]), latitude)
    loader_params = GtfsLoaderParams.model_validate(params)
    routes = RouteFilter.of(
        route_types=loader_params.route_types,
        agency_ids=loader_params.agency_ids,
        headway_model=loader_params.headway_model,
        extended_route_types=loader_params.extended_route_types,
    )
    profiles = []
    for path in auto:
        with _read_as_gtfs(Path(path)):
            profiles.append(feed_profile(Path(path), around, routes))
    days = effective_service_days(loader_params)
    pick = pick_days(profiles, days, around)
    if pick.shared is not None:
        return {**params, **pick.shared.model_dump()}
    for path, dates in zip(auto, pick.per_feed or [], strict=True):
        if dates is not None:
            explicit[path] = dates.model_dump()
    return {**params, "feed_dates": explicit}


class GtfsSameFeedTwice(ValueError):
    """One timetable file listed twice with different days (a file of its own, or
    a feed inside a zip of feeds): which days to use is the project's to say."""

    error_code = "gtfs_service_day_invalid"


_FETCH_IDENTITY = frozenset({"provider", "feed_id", "dataset_id", "url"})
"""The keys of a configured ``GtfsFetchSpec`` that say which feed; the rest
(force_refetch, timeout_s) are the server's to set. Which copy of a feed a
project reads is its pin (``resolve_source_with_context``)."""


def _fetch_specs(params: Mapping[str, Any]) -> list[GtfsFetchSpec]:
    """Each configured ``fetch_feeds`` entry as the feed it names."""
    from ghsci.loaders.builtins._gtfs_fetch import GtfsFetchSpec

    return [
        GtfsFetchSpec.model_validate(
            {k: v for k, v in entry.items() if k in _FETCH_IDENTITY}
        )
        for entry in params.get("fetch_feeds") or []
    ]


def _feed_sha256(path: str) -> str:
    from ghsci.loaders._fingerprint import sha256_file_checked

    # A symlink could be swapped to point at another file mid-life, and the
    # identity over its target's bytes would silently shift lineage.
    return sha256_file_checked(
        path, reject_symlinks=True, error_prefix="GtfsLoader: feed"
    )


class GtfsNoStopsInArea(ValueError):
    """The GTFS layer would be empty: no stop in the study area is served in the
    chosen hours on the chosen days. Named for the settings page that fixes it."""

    error_code = "gtfs_no_stops_in_area"


class GtfsAgencyUnknown(GtfsNoStopsInArea):
    """``agency_ids`` is set, but a feed's routes do not say which operator runs
    them and its ``agency.txt`` lists other than one: the filter cannot be applied."""


class GtfsFeedUnreadable(ValueError):
    """A feed's files cannot be read as GTFS (``_read_as_gtfs``), or gtfs-kit could
    not work out its stop statistics. Coded as the settings page codes a timetable
    it cannot read."""

    error_code = "gtfs_feed_unreadable"


@contextmanager
def _read_as_gtfs(feed_path: Path) -> Iterator[None]:
    """What a feed's files raise when they cannot be read as GTFS (a zip or CSV that
    does not parse, a date past what Python holds, a field gtfs-kit cannot type:
    ``_gtfs_fetch.UNREADABLE``) is ``GtfsFeedUnreadable``; a refusal that names
    itself (``error_code``) keeps its own code."""
    from ghsci.loaders.builtins._gtfs_fetch import UNREADABLE

    try:
        yield
    except UNREADABLE as exc:
        if isinstance(getattr(exc, "error_code", None), str):
            raise
        raise GtfsFeedUnreadable(
            f"GtfsLoader: the timetable {feed_path!s} cannot be read as GTFS: "
            f"{type(exc).__name__}: {exc}"
        ) from exc


def _read_before(
    path: Path,
    params: GtfsLoaderParams | None,
    read: dict[str, tuple[str | None, tuple[str, str] | None]],
) -> bool:
    """Whether a feed with the bytes of ``path`` is in ``read`` (the SHA-256 of each
    feed read so far, with its days); if not, it is now. Read before on the same
    days, it is read once (said in a warning); on other days (``params`` None: on
    none), the run is refused, as the stop ids would be the same."""
    with path.open("rb") as fh:
        digest = hashlib.file_digest(fh, "sha256").hexdigest()
    days = (
        (None, None)
        if params is None
        else (params.representative_date, params.date_range)
    )
    if digest not in read:
        read[digest] = days
        return False
    if read[digest] != days:
        raise GtfsSameFeedTwice(
            "The same timetable file is added twice, with different days. Remove "
            "one of them in the public transport settings."
        )
    _LOG.warning("GTFS feed %s is the same file as an earlier feed; read once", path)
    return True


class GtfsExpectations(ExpectationSet):
    expected_min_features: int = 0
    """``0`` because synthetic test fixtures may have zero in-window
    trips. Real-city applies tighten via project config."""


# ---------------------------------------------------------------------
# Internal record (one stop after headway computation).
# ---------------------------------------------------------------------


class _StopRecord(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=False, arbitrary_types_allowed=True
    )

    namespaced_stop_id: str  # `{feed_id}:{stop_id}`
    feed_id: str
    raw_stop_id: str
    geometry: BaseGeometry
    headway_min: float | None
    """``None`` when gtfs-kit could not derive a headway for the stop — NOT when it has
    zero in-window trips (``served_stops`` only admits ``count > 0``, so that state is
    unreachable). Every remaining cause, and each is REPORTED rather than silent:

    - the stop has exactly ONE in-window departure (a headway needs two, to form a gap);
    - its departure times are ones the headway engine cannot parse — see
      ``_gtfs_calendar.engine_unparseable_times`` (the loader logs it).

    A third cause used to exist and no longer can: when ``direction_id`` was populated on
    only SOME trips, gtfs-kit's split DISCARDED the rest, so stops served only by those
    trips lost their headway (and in fact vanished entirely). The split now requires the
    field on EVERY active trip — see ``_gtfs_calendar.direction_ids_complete``.

    The stop is still emitted — it exists, and belongs in ``pt_gtfs_any``. The
    indicator-side frequency gate drops it via the threshold comparison, so it correctly
    reads as "present but not frequent"."""
    num_trips: int
    route_types: list[int]
    agency_ids: list[str]
    interpolated: bool
    split_directions: bool | None = None
    service_coverage: float | None = None
    """Fraction of the requested analysis dates on which the stop has in-window
    service (1.0 for a single-date reduction; see ``coverage_model`` for how
    ``"reported_service"`` measures it). ``headway_min`` alone averages
    over SERVED dates only, so a stop served two days in ten looked exactly as
    frequent as one served daily; methodology v1 gates frequent-service
    predicates on this too. ``None`` on records from a pre-coverage cache, and when
    ``coverage_unmeasured``."""
    coverage_basis_days: int | None = None
    """How many analysis dates ``service_coverage`` is a share of: the requested dates
    inside the feed's calendar span. Stored under ``coverage_model="reported_service"``
    only, so the other models' records are as they were."""
    coverage_unmeasured: bool = False
    """``coverage_model="reported_service"`` on a single analysis date: the share of one
    day says nothing of the others, so ``service_coverage`` is ``None`` and a coverage
    gate (v1's) counts the stop as no frequent service."""
    headway_p85: float | None = None
    """85th-percentile mean headway across the served analysis dates (equals
    ``headway_min`` for a single date) — the representative-service reading the
    review asked for beside the mean; reported, not gated."""
    representative_date: str | None = None
    """The feed's representative date (feeds may have their own days)."""
    dates_outside_feed_span: int = 0
    """How many requested analysis dates fall outside the feed's declared
    calendar span (calendar.txt + calendar_dates.txt). A data-quality signal
    per GTFS best practice, not an error: the stop is emitted, and this says
    how much of the window the feed could not have answered."""


def _stop_record_to_json(rec: _StopRecord) -> dict[str, Any]:
    """JSON-serializable form of a ``_StopRecord`` for the Tier-2 stats cache —
    geometry as WKB hex, the rest plain scalars/lists."""
    return {
        "namespaced_stop_id": rec.namespaced_stop_id,
        "feed_id": rec.feed_id,
        "raw_stop_id": rec.raw_stop_id,
        "geometry_wkb_hex": shapely.wkb.dumps(rec.geometry).hex(),
        "headway_min": rec.headway_min,
        "num_trips": rec.num_trips,
        "route_types": rec.route_types,
        "agency_ids": rec.agency_ids,
        "interpolated": rec.interpolated,
        "split_directions": rec.split_directions,
        "service_coverage": rec.service_coverage,
        "coverage_basis_days": rec.coverage_basis_days,
        "coverage_unmeasured": rec.coverage_unmeasured,
        "headway_p85": rec.headway_p85,
        "dates_outside_feed_span": rec.dates_outside_feed_span,
        "representative_date": rec.representative_date,
    }


def _stop_record_from_json(d: dict[str, Any]) -> _StopRecord:
    """Inverse of ``_stop_record_to_json`` (cache read-back)."""
    return _StopRecord(
        namespaced_stop_id=d["namespaced_stop_id"],
        feed_id=d["feed_id"],
        raw_stop_id=d["raw_stop_id"],
        geometry=_upstreams.decode_wkb_hex(d["geometry_wkb_hex"]),
        headway_min=d["headway_min"],
        num_trips=d["num_trips"],
        route_types=d["route_types"],
        agency_ids=d["agency_ids"],
        interpolated=d["interpolated"],
        split_directions=d.get("split_directions"),
        service_coverage=d.get("service_coverage"),
        coverage_basis_days=d.get("coverage_basis_days"),
        coverage_unmeasured=bool(d.get("coverage_unmeasured", False)),
        headway_p85=d.get("headway_p85"),
        dates_outside_feed_span=int(d.get("dates_outside_feed_span", 0)),
        representative_date=d.get("representative_date"),
    )


# ---------------------------------------------------------------------
# Loader.
# ---------------------------------------------------------------------


@source_loader(
    provider="derived",
    integration_role="gtfs",
    upstream_loaders=["region"],
    transformation_steps=["derive"],
    standardized_contract="gtfs_v1",
    produces_feature_types=["pt_stop"],
    parameters=GtfsLoaderParams,
    expectation_set=GtfsExpectations,
)
class GtfsLoader:
    """Reads GTFS .zip feed(s) — operator-uploaded or service-fetched —
    computes per-stop headway via gtfs-kit, emits one ``pt_stop`` point
    feature per GTFS stop with computed headway in ``attributes_json``."""

    untimed_stops_in_area: int = 0
    """Stops inside the study area with no departure time on any trip, so left out
    (counted over every feed this loader computed; see ``_untimed_stops_in``)."""

    @staticmethod
    def source_selector_params(
        params: dict[str, Any], upstreams: dict[str, Any]
    ) -> dict[str, Any]:
        """Its sources are named by the configured feeds alone: the orchestrator
        finds their pins without ``resolve_runtime_params``, which downloads them."""
        return params

    _feeds_read: dict[str, tuple[str | None, tuple[str, str] | None]] | None = None
    """The feeds ``_load_and_compute`` has read, by the SHA-256 of their bytes, with
    the days each was read on: a feed is read once, whether it is a file of its own
    or one of a zip of feeds (``_read_before``)."""

    @classmethod
    def prefetch_source(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        cache_dir: Path | None = None,
        cache_catalog_path: Path | None = None,
        cache_enabled: bool = True,
        pinned: Mapping[str, ResolvedSource] | None = None,
        force_refresh: bool = False,
    ) -> None:
        """Warm the GTFS feed cache ahead of this loader's serial slot.

        Runs the loader's own download (its cache dir travels in
        ``params['fetch_cache_dir']``, so the orchestrator-level cache args are
        unused here), held to the project's pins: a feed whose pinned copy is
        gone fails here, by name, and its newer copy is never kept. The loader
        then finds each copy in the cache. ``single_flight`` inside
        ``fetch_feed`` makes a concurrent loader call join this download
        instead of re-issuing it. No-op without ``fetch_feeds``.
        """
        if params.get("fetch_feeds"):
            cls._download_fetched(
                params, force_refresh=force_refresh, pinned=pinned or {}
            )

    @classmethod
    def resolve_runtime_params(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Mode B: download every ``fetch_feeds`` entry (a pre-selected aggregator
        feed) into ``fetch_cache_dir`` and append its local path to ``feed_paths``,
        so the source hook + ``derive`` then run exactly as for uploads.

        No-op when there are no ``fetch_feeds``. Runs after the region upstream
        resolves and before the runner resolves the sources, which holds each
        downloaded copy to its pin (``resolve_source_with_context``).
        The Transitland API key is read from the environment, never from params,
        so it stays out of the idempotency key + lineage. ``force_refresh`` (the
        'refresh sources' apply intent) re-downloads instead of reusing the cache.
        """
        if params.get("fetch_feeds"):
            params = cls._download_fetched(params, force_refresh=force_refresh)
        if params.get("auto_days_year") and not params.get("representative_date"):
            params = _pick_days(params, upstreams)
        return params

    @classmethod
    def _download_fetched(
        cls,
        params: dict[str, Any],
        *,
        force_refresh: bool,
        pinned: Mapping[str, ResolvedSource] | None = None,
    ) -> dict[str, Any]:
        """Download every fetched feed; with ``pinned``, each pinned feed's copy
        only (the prefetch).

        A link another owner's project pins is read from this owner's slot of
        the cache (``link_cache_scope``), never from or over the other owner's
        copy: a link this project pins is read from the shared slot when that
        holds the pin, else from this owner's slot, held to the pin; one this
        project has not pinned from this owner's slot. With no other owner (one
        user, or no sign-in) every project reads the shared slot, as before."""
        from ghsci.loaders.builtins._gtfs_fetch import fetch_feed, fetch_key
        from ghsci.settings.gtfs_links import feed_source

        prefetch = pinned is not None
        pinned = pinned or {}

        cache_dir = params.get("fetch_cache_dir")
        if not cache_dir:
            raise ValueError(
                "GtfsLoader fetch requires 'fetch_cache_dir' (injected by the "
                "resolver from DeploymentConfig.cache.dir_for('gtfs')); none provided."
            )
        # Injected by the resolver from DeploymentConfig.gtfs.transitland_api_key
        # (the single config source — no os.environ reach-in here).
        api_key = params.get("transitland_api_key")
        # A link's kept key and the deadline of a link's download: injected by the
        # resolver for links only, so a catalogue feed is fetched as before.
        link_queries = params.get("link_queries") or {}
        link_deadline_s = params.get("fetch_link_deadline_s")
        catalog_path = params.get("fetch_cache_catalog_path")
        project_id = params.get("link_project_id")
        cache_enabled = bool(params.get("fetch_cache_enabled", True))
        downloaded: list[str] = []
        feed_dates = dict(params.get("feed_dates") or {})
        # Only the feed's identity comes from the config: rebuilding the shared
        # cross-project copy (force_refetch) is the apply's refresh intent alone,
        # and the read timeout is the server's.
        for spec in _fetch_specs(params):
            source = feed_source(spec.model_dump())
            pin = pinned.get(source.part)
            expected = None if pin is None else pin.identity_sha256
            if force_refresh:
                spec = spec.model_copy(update={"force_refetch": True})
            linked = spec.provider == "url"
            link_query = link_queries.get(spec.feed_id) if linked else None
            scope: str | None = None
            if linked and project_id and catalog_path:
                scope, expected = _owner_slot(
                    source_catalog_for(catalog_path),
                    project_id,
                    source.selector,
                    expected,
                    find_pin=not prefetch and not force_refresh,
                )
            path = fetch_feed(
                spec,
                Path(cache_dir),
                api_key=api_key,
                link_query=link_query,
                cache_catalog_path=Path(catalog_path) if catalog_path else None,
                cache_enabled=cache_enabled,
                deadline_s=link_deadline_s if linked else None,
                expected_sha256=expected,
                cache_scope=scope,
            )
            downloaded.append(str(path))
            key = fetch_key(spec)
            if key in feed_dates:
                feed_dates[downloaded[-1]] = feed_dates.pop(key)
        return {
            **params,
            "feed_paths": [*(params.get("feed_paths") or []), *downloaded],
            "fetched_paths": downloaded,
            **({"feed_dates": feed_dates} if feed_dates else {}),
        }

    @staticmethod
    def key_params(params: dict[str, Any]) -> dict[str, Any]:
        """What of ``params`` the reuse key reads (``KeyParamsHook``).

        An upload is staged under a new random name on every apply; its bytes
        are its source part (``upload:{i}``), so the key takes the feeds'
        positions, not their paths (and their own days by position). A fetched
        feed is the feed ``_FETCH_IDENTITY`` names, and its bytes its source
        part: how long a download may take and whether to rebuild the shared
        copy read no other file."""
        kept = dict(params)
        paths = kept.get("feed_paths")
        if isinstance(paths, list):
            position = {path: str(i) for i, path in enumerate(paths)}
            kept["feed_paths"] = len(paths)
            if isinstance(kept.get("feed_dates"), dict):
                kept["feed_dates"] = {
                    position.get(path, path): days
                    for path, days in kept["feed_dates"].items()
                }
        kept.pop("fetched_paths", None)  # the downloads' places: in feed_paths
        if isinstance(kept.get("fetch_feeds"), list):
            kept["fetch_feeds"] = [
                {k: v for k, v in entry.items() if k in _FETCH_IDENTITY}
                for entry in kept["fetch_feeds"]
            ]
        return kept

    @classmethod
    def source_selector(cls, params: dict[str, Any]) -> dict[str, str]:
        """One source part per feed: each fetched feed by its copy or feed id
        (``feed_source``), keyed by what is configured alone, so its pin is
        found before anything is downloaded; each upload by its place in the
        list (it is staged under a new name on every apply), keyed by its
        bytes."""
        from ghsci.settings.gtfs_links import feed_source

        parts = {
            f"upload:{i}": _feed_sha256(path)
            for i, path in enumerate(cls._uploads(params))
        }
        for spec in _fetch_specs(params):
            source = feed_source(spec.model_dump())
            parts[source.part] = source.selector
        return parts

    @classmethod
    def resolve_source_with_context(
        cls,
        params: dict[str, Any],
        *,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
        source_update_mode: SourceUpdateMode,
        pinned: Mapping[str, ResolvedSource],
    ) -> dict[str, ResolvedSource]:
        """Each feed's copy, as ``resolve_runtime_params`` downloaded it: its
        SHA-256 is its identity. A pinned feed must still be its pinned copy;
        one that is not (its upstream moved after its copy left the cache)
        fails alone, by name (``SourcePinUnavailable``), and every pin stays,
        as the runner moves pins only after a step succeeds. A new copy reaches
        a pinned project only through the update check."""
        from ghsci.loaders.pins import SourcePinUnavailable
        from ghsci.settings.gtfs_links import feed_source

        now = datetime.now(UTC)
        resolved: dict[str, ResolvedSource] = {}
        for i, path in enumerate(cls._uploads(params)):
            digest = _feed_sha256(path)
            resolved[f"upload:{i}"] = ResolvedSource(
                source_key=digest,
                provider="upload",
                source_uri=f"upload:{i}",
                identity_sha256=digest,
                content_sha256=digest,
                resolved_at=now,
                metadata={"replaced_in_place": False},
            )
        specs = _fetch_specs(params)
        fetched = list(params.get("fetched_paths") or [])
        if len(fetched) != len(specs):
            raise ValueError(
                "GtfsLoader.resolve_source_with_context: the fetched feeds are not "
                "downloaded yet (resolve_runtime_params runs first)"
            )
        for spec, path in zip(specs, fetched, strict=True):
            source = feed_source(spec.model_dump())
            digest = _feed_sha256(path)
            pin = pinned.get(source.part)
            if pin is not None:
                if pin.identity_sha256 != digest:
                    raise SourcePinUnavailable(
                        f"Transit timetable {spec.feed_id}",
                        "the copy this project was prepared from is no longer "
                        f"served (SHA-256 {pin.identity_sha256}, now {digest})",
                    )
                resolved[source.part] = pin
                continue
            resolved[source.part] = ResolvedSource(
                source_key=source.selector,
                provider=spec.provider,
                source_uri=source.uri,
                identity_sha256=digest,
                content_sha256=digest,
                resolved_at=now,
                metadata={"replaced_in_place": source.replaced_in_place},
            )
        return resolved

    @staticmethod
    def _uploads(params: Mapping[str, Any]) -> list[str]:
        """The uploaded feeds: ``feed_paths`` less the downloads appended to it
        (``fetched_paths``)."""
        paths = list(params.get("feed_paths") or [])
        return paths[: len(paths) - len(params.get("fetched_paths") or [])]

    @classmethod
    def external_file_reports(cls, params: dict[str, Any]) -> list[ExternalFileReport]:
        """Raw-zone inventory entries — one per configured GTFS feed zip."""
        return [
            ExternalFileReport(path=Path(feed), format="gtfs.zip")
            for feed in params.get("feed_paths") or []
        ]

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = GtfsLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        region_result: LoaderRunResult = upstreams["region"]
        region_polygon = _upstreams.region_polygon(
            region_result, params.region_record_ref, loader_name="GtfsLoader"
        )

        # Tier-2 artifact cache for the expensive gtfs-kit parse + headway
        # compute. The whole stop-record set is determined by the runner's input
        # fingerprint (feed bytes via their source parts + stats params +
        # region identity), so one cache entry keyed by it skips re-parsing every
        # feed on a rebuild; a changed feed / param / region → new fingerprint →
        # recompute. ``force_refresh`` recomputes regardless.
        from ghsci.loaders import _artifact_cache as ac

        def _compute(staging: Path) -> None:
            records = list(self._load_and_compute(params, region_polygon))
            (staging / "stop_records.json").write_text(
                json.dumps([_stop_record_to_json(r) for r in records])
            )

        key = ctx.input_fingerprint or ac.fingerprint(
            ctx.params, shapely.wkb.dumps(region_polygon).hex()
        )
        cached = ac.get_or_build_cached(
            ctx,
            ac.durable_base(ctx, "stats", tier=2) / key[:16],
            ["stop_records.json"],
            _compute,
            artifact_key=key,
            artifact_kind="gtfs_stop_statistics",
            producer="ghsci.loaders.gtfs",
            # "3": feed_id is the zip's content hash, not its file name.
            producer_version="3",
            input_manifest={"loader_input_fingerprint": ctx.input_fingerprint},
            force=ctx.force_refresh,
        )
        landing = cached.root_path
        all_records: list[_StopRecord] = [
            _stop_record_from_json(d)
            for d in json.loads((landing / "stop_records.json").read_text())
        ]
        if not all_records:
            kept = []
            if params.route_types is not None:
                kept.append("the modes it keeps (route_types)")
            elif params.headway_model != "gtfs_kit":
                kept.append(
                    "legacy's ten standard route types, not the extended ones "
                    "(100-1700)"
                )
            if params.agency_ids is not None:
                kept.append("the operators it keeps (agency_ids)")
            raise GtfsNoStopsInArea(
                "No stop in the study area has a departure in the chosen hours on "
                "the chosen days. Pick other days or hours, or another timetable."
                + (f" The project measures only {' and '.join(kept)}." if kept else "")
            )

        # Emit one pt_stop feature per stop record.
        time_start, time_end = time_window_to_hhmm(params.time_window)

        features: list[FeatureWrite] = []
        for rec in all_records:
            source_record_ref = (
                f"{params.source_record_ref_prefix}_{rec.namespaced_stop_id}"
            )
            feature_id = feature_id_for(
                feature_type_id, ctx.source_id, source_record_ref
            )
            features.append(
                FeatureWrite(
                    id=feature_id,
                    feature_type_id=feature_type_id,
                    type_slug="pt_stop",
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=wkb_hex(rec.geometry),
                    name=None,
                    source_record_ref=source_record_ref,
                    attributes_json={
                        "stop_id": rec.raw_stop_id,
                        "namespaced_stop_id": rec.namespaced_stop_id,
                        "feed_id": rec.feed_id,
                        "headway_min": rec.headway_min,
                        "headway_p85": rec.headway_p85,
                        "service_coverage": rec.service_coverage,
                        # Only where the coverage model stores them, so the stops of
                        # every other project are stored as they were.
                        **(
                            {
                                "coverage_basis_days": rec.coverage_basis_days,
                                "coverage_unmeasured": rec.coverage_unmeasured,
                            }
                            if rec.coverage_basis_days is not None
                            else {}
                        ),
                        "dates_outside_feed_span": rec.dates_outside_feed_span,
                        "num_trips": rec.num_trips,
                        "route_types": rec.route_types,
                        "agency_ids": rec.agency_ids,
                        "interpolated": rec.interpolated,
                        # JSON-safe: the DuckDB adapter serialises attributes with a
                        # plain json.dumps, which cannot encode a Pydantic model —
                        # persisting an explicit TimeOfDayWindow raw raises TypeError
                        # and kills the apply. (The RESOLVED band is the two fields
                        # below; this one is provenance — which spelling was used.)
                        "time_window": time_window_to_json(params.time_window),
                        "time_window_start": time_start,
                        "time_window_end": time_end,
                        "representative_date": rec.representative_date
                        or params.representative_date,
                        # No threshold_class / threshold_min / passes_threshold: a
                        # frequency cutoff is a VIEW of headway_min, not a fact about the
                        # stop, and baking one in froze a viz choice into the data while
                        # driving no indicator. The consumers classify (indicators on
                        # their own slug-encoded cutoff; the map via fmt.headwayClass).
                        "split_directions": (
                            rec.split_directions
                            if rec.split_directions is not None
                            else not params.legacy_no_direction_split
                        ),
                    },
                    valid_from=ctx.started_at,
                )
            )
        return CuratedWriteBatch(features=features)

    def _load_and_compute(
        self, params: GtfsLoaderParams, region_polygon: BaseGeometry
    ) -> Iterable[_StopRecord]:
        """Per-feed: load via gtfs-kit, optionally interpolate
        stop_times, restrict to AOI, compute per-stop headway
        within the configured window, namespace stop_ids, yield
        ``_StopRecord`` instances. A feed whose file is the same as an earlier
        one's (an upload also added from the catalogue, or a feed inside a zip of
        feeds also added on its own) is read once."""
        self._feeds_read = {}
        for feed_path in params.feed_paths:
            own = (params.feed_dates or {}).get(feed_path)
            feed_params: GtfsLoaderParams | None = None
            if own is not None:
                feed_params = params.model_copy(update=own.model_dump())
            elif params.representative_date is not None:
                feed_params = params
            if _read_before(Path(feed_path), feed_params, self._feeds_read):
                continue
            if feed_params is None:
                _LOG.warning(
                    "GTFS feed %s runs on none of the analysed days; left out",
                    feed_path,
                )
                continue
            yield from self._compute_one_feed(
                feed_path=Path(feed_path),
                params=feed_params,
                region_polygon=region_polygon,
            )

    def _compute_one_feed(
        self,
        *,
        feed_path: Path,
        params: GtfsLoaderParams,
        region_polygon: BaseGeometry,
    ) -> Iterable[_StopRecord]:
        """One feed's stops; a zip of feeds (one per mode, Melbourne's PTV) is
        each of its feeds in turn (``gtfs_parts``), one read before (a feed listed
        on its own too, or twice inside) left out. Held in its own method as a
        test seam: unit tests monkeypatch this to inject pre-built
        ``_StopRecord`` lists without exercising gtfs-kit."""
        from ghsci.loaders.builtins._gtfs_fetch import gtfs_parts

        read = {} if self._feeds_read is None else self._feeds_read
        with ExitStack() as stack:
            with _read_as_gtfs(feed_path):
                parts = stack.enter_context(gtfs_parts(feed_path))
            for part in parts:
                if part != feed_path and _read_before(part, params, read):
                    continue
                yield from self._compute_part(
                    feed_path=part, params=params, region_polygon=region_polygon
                )

    def _compute_part(
        self,
        *,
        feed_path: Path,
        params: GtfsLoaderParams,
        region_polygon: BaseGeometry,
    ) -> Iterable[_StopRecord]:
        """One GTFS feed's stops: read via gtfs-kit, cut to the study area,
        headways computed in the window."""
        import gtfs_kit as gk

        from ghsci.loaders.builtins._gtfs_fetch import check_feed_zip
        from ghsci.loaders.builtins._gtfs_slim import area_slim_zip

        with _read_as_gtfs(feed_path):
            check_feed_zip(feed_path)
            # The content, not the file name: an upload is staged under a new random
            # name on every apply, which gave every stop a new feature id each time.
            with feed_path.open("rb") as fh:
                feed_id = hashlib.file_digest(fh, "sha256").hexdigest()[:16]
            # Only the trips that call in the study area are read (see _gtfs_slim):
            # every per-stop value is unchanged, and a national feed's stop_times
            # never sits in memory whole.
            with tempfile.TemporaryDirectory(prefix="ghsci-gtfs-") as tmp:
                slim, blank_trips = area_slim_zip(
                    feed_path, region_polygon, Path(tmp) / "feed.zip"
                )
                feed = gk.read_feed(slim, dist_units="km")
        if feed.stop_times is None or feed.stop_times.empty:
            return  # no trip calls in the study area: the feed serves no stop here

        # The coverage of the service the headway reports (``coverage_model``) is a share
        # of the days the TIMETABLE describes, so its span is read before the filters: a
        # mode whose own calendar ends midweek is not running on the days after.
        reported = params.coverage_model == "reported_service"
        timetable_span = _feed_span(feed) if reported else None

        # Apply route_type / agency_id filters (``RouteFilter``, which the day pick
        # counts with too). Legacy has a mode for each of the ten standard route types
        # and no other, so under its model "no filter" means those.
        routes = RouteFilter.of(
            route_types=params.route_types,
            agency_ids=params.agency_ids,
            headway_model=params.headway_model,
            extended_route_types=params.extended_route_types,
        )
        if not routes.keeps_all:
            table = feed.routes
            agencies = (
                feed.agency["agency_id"].tolist()
                if feed.agency is not None and "agency_id" in feed.agency.columns
                else [None] * (0 if feed.agency is None else len(feed.agency))
            )
            kept = routes.route_ids(
                zip(
                    table["route_id"],
                    table["route_type"],
                    table["agency_id"]
                    if "agency_id" in table.columns
                    else [None] * len(table),
                    strict=True,
                ),
                agencies,
            )
            if params.route_types is None:
                extended = int(
                    (
                        (table["route_type"] >= 100)
                        & ~table["route_id"].astype(str).isin(kept)
                    ).sum()
                )
                if extended:
                    _LOG.warning(
                        "GTFS feed %s: routes of an extended route type (100-1700) "
                        "not counted: %d. Legacy GHSCI has a mode only for the ten "
                        "standard types; under v1 they count as their base mode.",
                        feed_path,
                        extended,
                    )
            feed = feed.restrict_to_routes(
                route_ids=table.loc[
                    table["route_id"].astype(str).isin(kept), "route_id"
                ].tolist()
            )

        # GTFS-spec arrival↔departure fallback fill. UNCONDITIONAL —
        # the spec says these are equivalent when one is missing, and
        # gtfs-kit's compute_stop_stats only consults departure_time
        # for headway math. Without this, arrival-only feeds produce
        # NaN headways (and therefore fail the threshold gate even
        # for legitimately frequent service). Codex M9 round-4 #1.
        feed = _fill_arrival_departure_fallback(feed)

        # Optional stop_times interpolation. Distinct from the
        # spec-mandated fallback fill above: this is the opt-in
        # linear interpolation between known timepoints in the same
        # trip, for feeds that have both columns blank for some
        # intermediate stops.
        interpolated = False
        if params.interpolate_stop_times:
            feed, interpolated = _interpolate_stop_times(feed)
            # Reported for the whole feed, as before the cut: a trip outside the
            # area with untimed rows still made this True.
            interpolated = interpolated or not blank_trips.isdisjoint(
                feed.trips["trip_id"].astype(str)
            )
        untimed = _untimed_stops_in(feed, region_polygon)
        if untimed:
            self.untimed_stops_in_area += untimed
            _LOG.warning(
                "GTFS feed %s: stops in the study area with no departure time on any "
                "trip: %d. GTFS allows blank times between timepoints; those stops are "
                "left out of the layer unless interpolate_stop_times fills the times in.",
                feed_path,
                untimed,
            )

        # A frequencies.txt template trip stands for every departure of its
        # frequency, its own times ignored; gtfs-kit counts it once. Materialise them
        # for the served-stops gate and num_trips under every model, and for gtfs-kit's
        # headways. Legacy's counter (and legacy_corrected) has its own frequency rule
        # (_gtfs_legacy_headway), so it reads the feed as legacy read it.
        # ponytail: a second stop_times while both live (frequency feeds only).
        frequencies = getattr(feed, "frequencies", None)
        expanded = (
            feed.expand_frequencies()
            if frequencies is not None and not frequencies.empty
            else feed
        )
        if params.headway_model == "gtfs_kit":
            feed = expanded

        # See _gtfs_calendar.engine_unparseable_times: the served-stops gate reads times
        # with pandas, the headway engine with gtfs-kit's stricter grammar. Stops served
        # only by rows the engine cannot read are emitted with a null headway and read as
        # "no frequent service". We keep them — but we say so rather than failing quietly.
        unparseable = engine_unparseable_times(feed.stop_times)
        if unparseable:
            _LOG.warning(
                "GTFS feed %s: %d stop_times rows have a departure_time the headway "
                "engine cannot read (GTFS requires HH:MM:SS). Stops served only by those "
                "trips will carry no headway and will not count as frequent service.",
                feed_path,
                unparseable,
            )

        # Headway computation.
        time_start, time_end = time_window_to_hhmm(params.time_window)
        dates = analysis_dates(params)
        # A date past the feed's calendar is absence of data, not of service: it is
        # left out, so the coverage share is taken over the dates the feed describes.
        span = timetable_span if reported else _feed_span(feed)
        in_span = (
            dates if span is None else [d for d in dates if span[0] <= d <= span[1]]
        )
        outside_span = len(dates) - len(in_span)
        if outside_span:
            _LOG.warning(
                "GTFS feed %s: %d of %d requested analysis date(s) fall outside the "
                "feed's declared calendar span; they are absence of data, not absence "
                "of service, so they are left out of the headways and the coverage "
                "share. Recorded per stop as dates_outside_feed_span.",
                feed_path,
                outside_span,
                len(dates),
            )
        if not in_span:
            return
        dates = in_span
        unmeasured = reported and len(dates) == 1
        if unmeasured:
            _LOG.warning(
                "GTFS feed %s: one analysis date (%s), so no stop's service coverage is "
                "measured, and a methodology that gates on it (v1) counts no stop as "
                "frequent service. Measure a week (a date_range) instead.",
                feed_path,
                dates[0],
            )
        if params.headway_model != "gtfs_kit":
            # Legacy always splits by direction (a missing direction_id is a direction
            # of its own; ``legacy_corrected`` takes the next stop), unless the project
            # pools them.
            split_directions = not params.legacy_no_direction_split
            stats = legacy_stop_stats(
                feed,
                dates=dates,
                time_start=time_start,
                time_end=time_end,
                split_directions=split_directions,
                corrected=params.headway_model == "legacy_corrected",
            )
            if split_directions and "directions_labelled" in stats.columns:
                pooled = int((~stats["directions_labelled"]).sum())
                if pooled:
                    _LOG.warning(
                        "GTFS feed %s: %d of %d stops have a counted departure from a trip "
                        "with no direction_id. Those trips are one group, not told apart by "
                        "direction, so the headway there can be as short as half of what "
                        "each direction has; the stops are stored with split_directions "
                        "false (headway_model=legacy_corrected).",
                        feed_path,
                        pooled,
                        len(stats),
                    )
        else:
            per_date, split_directions = _gtfs_kit_stats(
                feed, feed_path, params, dates, time_start, time_end
            )

        # Codex M9 review round 2 #1 (MEDIUM): gtfs-kit's
        # ``num_trips`` from compute_stop_stats counts all-day
        # trips, NOT trips within the headway window. So a stop
        # with only midday service would get num_trips > 0 but
        # mean_headway=None — the served_stops gate must NOT
        # rely on that count or it leaks out-of-window-only stops
        # back into the curated layer. Compute the in-window count
        # ourselves: stop_times rows whose trip is active on the
        # representative_date AND whose departure_time falls within
        # the configured window. This becomes BOTH the served_stops
        # gate AND the emitted ``num_trips`` value (the indicator-
        # relevant count, not gtfs-kit's all-day reading).
        by_direction = reported and split_directions
        in_window_counts, served_days, served_by_direction = _in_window_counts_and_days(
            feed=expanded,
            dates=dates,
            time_start=time_start,
            time_end=time_end,
            by_direction=by_direction,
        )
        # gtfs-kit's rows, one per stop; under ``reported_service`` its coverage is taken
        # from the in-window days of the direction whose headway is reported (of the
        # stop, pooled).
        if params.headway_model == "gtfs_kit":
            stats = reduce_stop_stats(
                per_date,
                dates=dates,
                split_directions=split_directions,
                served_days=(
                    (served_by_direction if by_direction else served_days)
                    if reported
                    else None
                ),
            )

        # Build the (stop_id → route_types, agency_ids) lookup once
        # so each per-stop record carries the metadata indicators
        # may want to filter on.
        stop_routes = _per_stop_route_metadata(feed)

        # Codex M9 review #1 (HIGH): only emit stops with at least
        # one IN-WINDOW trip after the operator's filters. The
        # served_stops gate uses the in-window count, NOT the
        # gtfs-kit all-day num_trips that would over-include
        # out-of-window-only service.
        served_stops = {sid for sid, count in in_window_counts.items() if count > 0}

        # Build stop point geometries from feed.stops directly.
        # gtfs-kit's geometrize_stops has been flaky across versions;
        # the stops DataFrame's stop_lat/stop_lon columns are the
        # GTFS spec's primary representation, so building the Point
        # directly is more robust.
        # One lookup per stop (it was a scan of every stats row per stop).
        stats_by_stop: dict[Any, dict[Any, Any]] = (
            stats.assign(_sid=stats["stop_id"].astype(str))
            .drop_duplicates("_sid")
            .set_index("_sid")[
                [
                    c
                    for c in (
                        "mean_headway",
                        "headway_p85",
                        "service_coverage",
                        "directions_labelled",
                    )
                    if c in stats.columns
                ]
            ]
            .to_dict("index")
        )
        stops_df = feed.stops
        stops_df = stops_df[stops_df["stop_id"].astype(str).isin(served_stops)]
        for _, row in stops_df.iterrows():
            stop_id = str(row["stop_id"])
            geom = shapely.geometry.Point(row["stop_lon"], row["stop_lat"])
            if not region_polygon.intersects(geom):
                continue
            namespaced = f"{feed_id}:{stop_id}"
            stop_stats = stats_by_stop.get(stop_id)
            headway_min: float | None = None
            headway_p85: float | None = None
            service_coverage: float | None = None
            stop_split = split_directions
            if stop_stats is not None:
                hw = stop_stats["mean_headway"]
                if hw == hw:  # not NaN
                    headway_min = float(hw)
                p85 = stop_stats["headway_p85"]
                if p85 == p85:
                    headway_p85 = float(p85)
                cov = stop_stats["service_coverage"]
                if cov == cov:
                    service_coverage = float(cov)
                if "directions_labelled" in stop_stats:
                    stop_split = split_directions and bool(
                        stop_stats["directions_labelled"]
                    )
            if params.headway_model == "gtfs_kit" and not reported:
                # The share of dates with a departure IN the window (TCQSM): gtfs-kit's
                # rows count any departure that day, so a stop served midday every
                # day and in the window one day in five read as covered. (Under
                # ``reported_service`` the reduction took the same days per direction.)
                service_coverage = served_days.get(stop_id, 0) / len(dates)
            if unmeasured:
                service_coverage = None
            # num_trips is the IN-WINDOW count we computed above —
            # NOT gtfs-kit's all-day reading. Indicator-relevant
            # semantics; matches the headway window.
            num_trips = in_window_counts.get(stop_id, 0)
            meta = stop_routes.get(stop_id, {"route_types": [], "agency_ids": []})
            yield _StopRecord(
                namespaced_stop_id=namespaced,
                feed_id=feed_id,
                raw_stop_id=stop_id,
                geometry=geom,
                headway_min=headway_min,
                num_trips=num_trips,
                route_types=sorted(meta["route_types"]),
                agency_ids=sorted(meta["agency_ids"]),
                interpolated=interpolated,
                split_directions=stop_split,
                service_coverage=service_coverage,
                coverage_basis_days=len(dates) if reported else None,
                coverage_unmeasured=unmeasured,
                headway_p85=headway_p85,
                dates_outside_feed_span=outside_span,
                representative_date=params.representative_date,
            )


def _gtfs_kit_stats(
    feed: Any,
    feed_path: Path,
    params: GtfsLoaderParams,
    dates: list[str],
    time_start: str,
    time_end: str,
) -> tuple[Any, bool]:
    """gtfs-kit's per-stop statistics (a row per stop, direction when split, and date),
    and whether they were split by direction. ``reduce_stop_stats`` makes them one row
    per stop, once the in-window days it may take the coverage from are counted."""
    # Probe EVERY analysis date, not just representative_date: gtfs-kit raises for any
    # single date whose active trips all have a blank direction_id, so a verdict taken
    # on one date and applied to a 43-date range crashes the entire ingest the first
    # time a holiday timetable inside the range omits the field.
    split_directions = (
        not params.legacy_no_direction_split
        and _feed_has_usable_direction_ids_across(feed, dates)
    )
    if not params.legacy_no_direction_split and not split_directions:
        # Say WHICH problem it is. "No usable direction_id" is a lie for the far more
        # common partial case, and the two have different remedies.
        _LOG.warning(
            "GTFS feed %s: direction_id is not populated on every active trip across "
            "the %d analysis date(s) from %s, so headways are computed WITHOUT the "
            "direction split (pooled across directions, not the min per direction). "
            "Splitting would have made gtfs-kit DISCARD the trips missing the field, "
            "leaving the stops they serve with no headway at all — a methodology "
            "change is preferable to losing stops.",
            feed_path,
            len(dates),
            params.representative_date,
        )
    timed = copy.copy(_timed_trips_only(feed))
    # gtfs-kit maps this column to seconds and sorts them. Mapped from ``string``,
    # pandas 3.1 keeps a blank as pd.NA, which no sort can compare; from ``object``
    # it is the float NaN it was on 3.0, so every headway is as it was.
    timed.stop_times = feed.stop_times.astype({"departure_time": object})
    try:
        stats = timed.compute_stop_stats(
            dates=dates,
            headway_start_time=time_start,
            headway_end_time=time_end,
            split_directions=split_directions,
        )
    except Exception as exc:
        raise GtfsFeedUnreadable(
            f"GtfsLoader: gtfs-kit compute_stop_stats failed on "
            f"feed {feed_path!s} for {len(dates)} date(s) "
            f"({dates[0]}…{dates[-1]}): {type(exc).__name__}: {exc}"
        ) from exc

    return stats, split_directions


def _timed_trips_only(feed: Any) -> Any:
    """``feed`` with only the trips that have stop times, for gtfs-kit's statistics.

    The area cut keeps every trip but only the stop times of the trips that call in
    the area. gtfs-kit joins each date's active trips to the stop times, so on a date
    when only trips outside the area run the join is empty, and it raised ``At least
    one trip direction ID value must be non-NaN`` (split by direction) or failed on the
    empty result (pooled). Without those trips such a date has no active trip, and
    gtfs-kit skips a date with none (no rows). A trip without stop times adds nothing
    to any stop, so no headway moves. A shallow copy: the stop times are the feed's
    own. What is decided for the whole feed (the direction split, the date span, the
    ``interpolated`` flag) still reads ``feed``, every trip."""
    trips = feed.trips
    timed = trips["trip_id"].isin(feed.stop_times["trip_id"])
    if bool(timed.all()):
        return feed
    cut = copy.copy(feed)
    cut.trips = trips[timed]
    return cut


def _active_trips_on(feed: Any, date: str) -> Any:
    """The feed's trips active on ``date`` — or ``None`` when the feed has no service
    that day. Distinguishing "no service" from "service without direction_id" is what
    lets ``_feed_has_usable_direction_ids_across`` skip empty days instead of reading
    them as unusable."""
    trips = getattr(feed, "trips", None)
    if trips is None or trips.empty:
        return None
    if "service_id" not in trips.columns:
        return trips
    try:
        active_services = feed.get_active_services(date)
    except Exception:
        active_services = _active_services_fallback(feed, date)
    if active_services is None or len(active_services) == 0:
        return None
    relevant = trips[trips["service_id"].isin(active_services)]
    return None if relevant.empty else relevant


def _feed_has_usable_direction_ids_across(feed: Any, dates: list[str]) -> bool:
    """Whether ``compute_stop_stats(split_directions=True)`` is safe across **every date
    the headway is computed over** — the only question the loader ever asks. (There is no
    single-date variant: it was exactly this function with a one-element list, so it was
    deleted rather than maintained twice.)

    **The rule is EVERY active trip carries a ``direction_id``, not any.** The difference
    is data loss. When splitting, gtfs-kit **discards** null-direction trips outright::

        # gtfs_kit/stops.py, compute_stop_stats_0
        f = f.loc[lambda x: x.direction_id.notnull()]

    ``direction_id`` is an OPTIONAL GTFS field and partial population is routine (merged
    multi-operator feeds, loop routes). Under an "any non-blank" rule, one route populating
    it enables the split — and every trip on the routes that did NOT is thrown away. A stop
    served only by those was still emitted (the gate ignores direction) with
    ``num_trips > 0`` and ``headway_min=None``, so it read as "present but not frequent"
    and vanished from every frequency-gated transit indicator. Silently.

    Requiring full population instead costs the split for such a feed — headways are pooled
    across directions rather than taken as the min of each — a METHODOLOGY difference, not
    a data loss. Losing a methodology beats losing stops. ``_compute_one_feed`` logs the
    downgrade so the operator knows why. The predicate itself lives in
    ``_gtfs_calendar.direction_ids_complete`` because the settings PREFLIGHT must answer it
    identically off raw CSV tables, or it reports a split the run never performed.

    **Across every date, not just the representative one.** gtfs-kit raises
    ``ValueError("At least one trip direction ID value must be non-NaN.")`` for ANY date
    whose active trips all carry a blank ``direction_id``. Taking the verdict from
    ``representative_date`` alone and then handing ``compute_stop_stats`` a 43-date
    ``date_range`` therefore **crashes the whole GTFS ingest** the first time a holiday
    timetable inside that range omits the field — and real feeds do that routinely (a
    public-holiday replacement service is the classic case). The bundled Las Palmas feed
    carries ``direction_id`` every day, so the shipped example hides this entirely.

    Dates with NO active service are SKIPPED rather than counted as unusable: they
    contribute nothing to the headway, and reading an empty day as "no direction ids"
    would needlessly disable splitting for the entire feed. Each served date's trips are
    resolved ONCE — re-deriving them per date would double the ``get_active_services`` +
    ``isin`` scans (88 where 44 suffice, on the shipped example's 44-weekday range)."""
    served = [t for d in dates if (t := _active_trips_on(feed, d)) is not None]
    return bool(served) and all(direction_ids_complete(t) for t in served)


def _fill_arrival_departure_fallback(feed: Any) -> Any:
    """GTFS spec: ``arrival_time`` and ``departure_time`` are
    equivalent fallbacks when one is missing. gtfs-kit's
    ``compute_stop_stats`` only consults ``departure_time`` for
    headway calculations, so an arrival-only feed produces NaN
    headways (every stop fails the threshold gate, even when
    service is genuinely frequent). Apply the spec fallback to a
    copy of the feed BEFORE calling ``compute_stop_stats`` so the
    headway numbers reflect actual in-window service.

    Distinct from ``_interpolate_stop_times``: this fill is
    UNCONDITIONAL (it's the spec-mandated fallback semantics),
    while the linear interpolation is opt-in for feeds with both
    columns blank at intermediate stops. Idempotent — re-running
    on a feed that already has both columns populated is a no-op.
    Codex M9 round-4 #1.
    """
    st = getattr(feed, "stop_times", None)
    if st is None or st.empty:
        return feed
    filled = fill_arrival_departure(st)
    if filled is st:
        # The shared primitive returns the input unchanged only when both time
        # columns are absent (truly malformed — let downstream gtfs-kit raise);
        # leave the feed as-is in that case.
        return feed
    new_feed = feed.copy()
    new_feed.stop_times = filled
    return new_feed


def _compute_in_window_trip_counts(
    *,
    feed: Any,
    dates: list[str],
    time_start: str,
    time_end: str,
) -> dict[str, int]:
    """Per-stop count of trips whose service is active on an analysis date AND
    whose departure_time at the stop falls within ``[time_start, time_end]``, both ends
    inclusive (the legacy headway model's own window excludes its end).

    Over several ``dates`` (a ``date_range`` reduction) the per-date counts are
    folded with MAX — the busiest analysis day's in-window trip count. Max, not
    sum (a 44-day total is not a per-day service level) and not mean (a stop
    served on 1 of 44 dates would round to 0 and be gated out, where v0 keeps it
    and averages over its one served date).

    Distinct from gtfs-kit's ``compute_stop_stats(...).num_trips``,
    which counts all-day trips on the date and would over-include
    out-of-window-only service if used as the served_stops gate
    or the indicator's per-stop trip count (Codex M9 round-2 #1).

    Implementation: filter stop_times to active-on-date trips, then
    compare the effective time to the window as seconds-since-midnight.
    GTFS uses HH:MM:SS (with possible >24h for cross-midnight trips);
    comparing in seconds (not lexicographically) stays correct for both
    >24h times and feeds that omit zero-padding ("9:30:00").
    """
    return _in_window_counts_and_days(
        feed=feed, dates=dates, time_start=time_start, time_end=time_end
    )[0]


def _in_window_counts_and_days(
    *,
    feed: Any,
    dates: list[str],
    time_start: str,
    time_end: str,
    by_direction: bool = False,
) -> tuple[dict[str, int], dict[str, int], dict[tuple[str, int], int]]:
    """:func:`_compute_in_window_trip_counts` (the busiest date's in-window trips
    per stop) and, from the same pass, the number of ``dates`` on which each stop
    has an in-window departure: the days its service is measured on. With
    ``by_direction``, those days per ``(stop_id, direction_id)`` as well (a trip with
    no ``direction_id`` is in none, as gtfs-kit's split leaves it out); else ``{}``."""
    import pandas as pd

    from ghsci.loaders.builtins._gtfs_calendar import _effective_seconds

    # Feed-local, after preparation: no cache survives mutations or another feed.
    prepared_times = _effective_seconds(feed.stop_times) if dates else None

    folded: dict[str, int] = {}
    served: dict[str, int] = {}
    served_by_direction: dict[tuple[str, int], int] = {}
    directions: dict[str, int] = {}
    if by_direction and "direction_id" in feed.trips.columns:
        labels = pd.to_numeric(feed.trips["direction_id"], errors="coerce")
        labelled = labels.notna()
        directions = dict(
            zip(
                feed.trips.loc[labelled, "trip_id"].astype(str),
                labels[labelled].astype(int),
                strict=True,
            )
        )
    for date in dates:
        in_window = _in_window_stop_times_on_date(
            feed=feed,
            date=date,
            time_start=time_start,
            time_end=time_end,
            effective_seconds=prepared_times,
        )
        if in_window.empty:
            continue
        for sid, count in in_window.groupby("stop_id").size().items():
            stop_id = str(sid)
            if count > folded.get(stop_id, 0):
                folded[stop_id] = int(count)
            served[stop_id] = served.get(stop_id, 0) + 1
        if directions:
            pairs = pd.DataFrame(
                {
                    "stop_id": in_window["stop_id"].astype(str),
                    "direction_id": in_window["trip_id"].astype(str).map(directions),
                }
            ).dropna()
            for key in pairs.drop_duplicates().itertuples(index=False, name=None):
                pair = (str(key[0]), int(key[1]))
                served_by_direction[pair] = served_by_direction.get(pair, 0) + 1
    return folded, served, served_by_direction


def reduce_stop_stats(
    stats: Any,
    *,
    dates: list[str],
    split_directions: bool,
    served_days: Mapping[Any, int] | None = None,
) -> Any:
    """Collapse gtfs-kit's per-date stop stats to one row per stop with
    ``mean_headway``, ``headway_p85`` and ``service_coverage``.

    ``mean_headway`` keeps the v0 reduction exactly: the MEAN across dates per
    (stop[, direction]) — over SERVED dates only, because a stop with no
    service on a date has no row for it (mirrors v0 ``get_hlc_stop_frequency``'s
    ``groupby(['stop_id','direction_id']).mean()``) — then the MIN across
    directions (Conveyal R5 / OpenTripPlanner convention).

    The two additions make intermittent service visible instead of laundering
    it into a good headway: ``service_coverage`` is the share of REQUESTED
    dates on which the stop has any in-window row, and ``headway_p85`` the
    85th percentile of the per-date mean headways (min across directions).
    A single-date reduction has coverage 1.0 and p85 == mean.

    ``served_days`` (``coverage_model="reported_service"``) is the number of ``dates``
    on which each ``(stop_id, direction_id)`` has a departure in the window (each
    ``stop_id`` when the directions are pooled). ``service_coverage`` is then the share
    of the direction whose headway is reported: the lowest; of two as low, the better
    covered; for a stop with no headway, its best covered direction. A direction
    frequent on Mondays only, at a stop served hourly the other way every day, has a
    coverage of 0.2, not 1.0.
    """
    import pandas as pd

    if "mean_headway" not in stats.columns:
        empty = stats[["stop_id"]].drop_duplicates().copy()
        return empty.assign(mean_headway=None, headway_p85=None, service_coverage=None)

    multi = len(dates) > 1 and "date" in stats.columns
    keys = ["stop_id"]
    if split_directions and "direction_id" in stats.columns:
        keys.append("direction_id")

    if multi:
        coverage = stats.groupby("stop_id")["date"].nunique().rename(
            "service_coverage"
        ) / float(len(dates))
        per_key = stats.groupby(keys, as_index=False).agg(
            mean_headway=("mean_headway", "mean"),
            headway_p85=("mean_headway", lambda v: v.quantile(0.85)),
        )
    else:
        coverage = pd.Series(
            1.0, index=stats["stop_id"].unique(), name="service_coverage"
        )
        per_key = stats[keys + ["mean_headway"]].copy()
        per_key["headway_p85"] = per_key["mean_headway"]

    if served_days is not None:
        keyed = (
            zip(
                per_key["stop_id"].astype(str),
                per_key["direction_id"].astype(int),
                strict=True,
            )
            if len(keys) > 1
            else per_key["stop_id"].astype(str)
        )
        per_key["service_coverage"] = [
            served_days.get(key, 0) / len(dates) for key in keyed
        ]
        reported = per_key.sort_values(
            ["stop_id", "mean_headway", "service_coverage"],
            ascending=[True, True, False],
            na_position="last",
        ).drop_duplicates("stop_id")
        coverage = reported.set_index("stop_id")["service_coverage"]
        per_key = per_key.drop(columns="service_coverage")

    if len(keys) > 1:
        per_key = per_key.groupby("stop_id", as_index=False).agg(
            mean_headway=("mean_headway", "min"),
            headway_p85=("headway_p85", "min"),
        )
    per_key = per_key.merge(
        coverage.rename_axis("stop_id").reset_index(), on="stop_id", how="left"
    )
    return per_key[["stop_id", "mean_headway", "headway_p85", "service_coverage"]]


def dates_outside_feed_span(feed: Any, dates: list[str]) -> int:
    """How many of ``dates`` (YYYYMMDD) fall outside the feed's declared
    service span — the union of ``calendar.txt`` ``start_date``..``end_date``
    and every ``calendar_dates.txt`` date. Zero when the feed declares no
    span at all (nothing to check against)."""
    span = _feed_span(feed)
    if span is None:
        return 0
    return sum(1 for d in dates if d < span[0] or d > span[1])


def _feed_span(feed: Any) -> tuple[str, str] | None:
    """The feed's first and last declared service dates (``YYYYMMDD``), or None. A
    date left blank (missing, as gtfs-kit reads it) declares none: compared with the
    others, it failed the run uncoded."""
    lo: str | None = None
    hi: str | None = None
    calendar = getattr(feed, "calendar", None)
    if calendar is not None and len(calendar) > 0:
        starts = calendar["start_date"].dropna().astype(str)
        ends = calendar["end_date"].dropna().astype(str)
        if len(starts) and len(ends):
            lo, hi = starts.min(), ends.max()
    calendar_dates = getattr(feed, "calendar_dates", None)
    if calendar_dates is not None and len(calendar_dates) > 0:
        cd = calendar_dates["date"].dropna().astype(str)
        if len(cd):
            lo = cd.min() if lo is None else min(lo, cd.min())
            hi = cd.max() if hi is None else max(hi, cd.max())
    if lo is None or hi is None:
        return None
    return lo, hi


def _in_window_stop_times_on_date(
    *,
    feed: Any,
    date: str,
    time_start: str,
    time_end: str,
    effective_seconds: Any = None,
) -> Any:
    """Single-date in-window stop times (one row per trip and stop). See the caller."""
    try:
        active_services = feed.get_active_services(date)
    except Exception:
        # Fallback: union calendar + calendar_dates manually (shared primitive).
        active_services = _active_services_fallback(feed, date)
    if active_services is None or len(active_services) == 0:
        return feed.stop_times.iloc[0:0]
    active = {str(s) for s in active_services}
    trips_today = feed.trips[feed.trips["service_id"].astype(str).isin(active)]
    if trips_today.empty:
        return feed.stop_times.iloc[0:0]
    # The active-trips + effective-time window filter (with the spec's
    # arrival/departure fallback, compared as seconds-since-midnight so GTFS >24h
    # and non-zero-padded times work) is ``in_window_stop_times``.
    return in_window_stop_times(
        feed.stop_times,
        set(trips_today["trip_id"].astype(str)),
        start_hhmmss=time_start,
        end_hhmmss=time_end,
        effective_seconds=effective_seconds,
    )


def _active_services_fallback(feed: Any, date: str) -> list[str]:
    """Compute active service_ids on ``date`` (YYYYMMDD) when
    ``feed.get_active_services`` isn't available. Delegates to the shared,
    dtype-agnostic ``active_service_ids``, which honors ``calendar.txt`` (weekday flags + start/end range) and
    ``calendar_dates.txt`` (exception_type 1 = add / 2 = remove)."""
    return list(
        active_service_ids(
            getattr(feed, "calendar", None),
            getattr(feed, "calendar_dates", None),
            date,
        )
    )


def _untimed_stops_in(feed: Any, area: BaseGeometry) -> int:
    """How many stops inside ``area`` have no departure time on any of their
    ``stop_times`` rows: the in-window count reads departures, so they are dropped."""
    st = feed.stop_times
    timed = set(st.loc[st["departure_time"].notna(), "stop_id"].astype(str))
    stops = feed.stops[
        feed.stops["stop_id"].astype(str).isin(set(st["stop_id"].astype(str)) - timed)
    ]
    points = shapely.points(stops["stop_lon"].to_numpy(), stops["stop_lat"].to_numpy())
    return int(shapely.intersects(area, points).sum())


def _interpolate_stop_times(feed: Any) -> tuple[Any, bool]:
    """Linear-interpolate nulls in ``stop_times.arrival_time`` /
    ``departure_time`` per trip_id. Returns ``(feed, did_interpolate)``;
    only sets ``did_interpolate=True`` when there were actual nulls
    to fill (operators with clean feeds get ``False`` even with the
    flag enabled)."""
    import pandas as pd

    # Reset to a clean unique RangeIndex so the per-trip interpolation can be
    # written back by label alignment without ambiguity (see the assignment at
    # the end of this function).
    st = feed.stop_times.copy().reset_index(drop=True)
    has_arrival_null = st["arrival_time"].isna().any()
    has_departure_null = st["departure_time"].isna().any()
    if not (has_arrival_null or has_departure_null):
        return feed, False

    def _from_seconds(secs: pd.Series) -> pd.Series:
        # Format back to HH:MM:SS allowing >24h per GTFS spec.
        return secs.apply(
            lambda x: (
                f"{int(x // 3600):02d}:{int((x % 3600) // 60):02d}:{int(x % 60):02d}"
                if x == x
                else None
            )
        )

    # HH:MM:SS strings (possibly >24h) as seconds.
    a = feed_time_seconds(st["arrival_time"])
    d = feed_time_seconds(st["departure_time"])
    # GTFS spec: arrival_time and departure_time are equivalent
    # fallbacks for each other when one is missing.
    a = a.fillna(d)
    d = d.fillna(a)

    # Group-wise linear interpolation, ordered by stop_sequence within each
    # trip. ``group_keys=False`` keeps each group's original (reset) index
    # labels, so the concatenated result aligns back to ``st`` by label — every
    # interpolated value lands on its own stop row regardless of grouped order.
    # (The previous ``reset_index()`` produced a fresh order-shuffled index that
    # pandas label-aligned against ``st``, scrambling times across rows.)
    def _interp_group(g: pd.DataFrame) -> pd.DataFrame:
        ordered = g.sort_values("stop_sequence")
        return ordered[["_a", "_d"]].interpolate()

    filled = (
        st.assign(_a=a, _d=d)
        .groupby("trip_id", sort=False, group_keys=False)[["stop_sequence", "_a", "_d"]]
        .apply(_interp_group)
    )
    st["arrival_time"] = _from_seconds(filled["_a"])
    st["departure_time"] = _from_seconds(filled["_d"])
    new_feed = feed.copy()
    new_feed.stop_times = st
    return new_feed, True


def _per_stop_route_metadata(feed: Any) -> dict[str, dict[str, list[Any]]]:
    """Build a stop_id → ``{route_types: [...], agency_ids: [...]}``
    map by joining stop_times → trips → routes. Used to enrich
    each emitted stop's attributes_json with the modes / agencies
    visiting it."""
    import pyarrow as pa
    import pyarrow.compute as pc

    if (
        "stop_times" not in dir(feed)
        or feed.stop_times is None
        or feed.stop_times.empty
    ):
        return {}
    # Each trip to its route first, then the distinct (stop, route) pairs: a few
    # thousand, from millions of (stop, trip) rows in a city. In Arrow, as a
    # pandas map would build a Python string per row (~0.3 GB in Rome).
    trips = feed.trips.drop_duplicates("trip_id")
    at = pc.index_in(
        pa.array(feed.stop_times["trip_id"]), value_set=pa.array(trips["trip_id"])
    )
    pairs = (
        pa.table(
            {
                "stop_id": pa.array(feed.stop_times["stop_id"]),
                "route_id": pc.take(pa.array(trips["route_id"]), at),
            }
        )
        .group_by(["stop_id", "route_id"])
        .aggregate([])
        .to_pandas()
    )
    routes_cols = [
        c for c in ("route_id", "route_type", "agency_id") if c in feed.routes.columns
    ]
    routes = feed.routes[routes_cols]
    joined = pairs.merge(routes, on="route_id", how="left")
    out: dict[str, dict[str, list[Any]]] = {}
    for stop_id, group in joined.groupby("stop_id"):
        rt = []
        ag = []
        if "route_type" in group.columns:
            rt = sorted(set(int(x) for x in group["route_type"].dropna().tolist()))
        if "agency_id" in group.columns:
            ag = sorted(set(str(x) for x in group["agency_id"].dropna().tolist()))
        out[str(stop_id)] = {"route_types": rt, "agency_ids": ag}
    return out


__all__ = [
    "GtfsExpectations",
    "GtfsLoader",
    "GtfsLoaderParams",
]
