"""``GtfsLoader`` — derives per-stop headway features from operator-
supplied GTFS feeds (M9).

Per ``docs/architecture/M9_PLAN.md`` (research-validated): the GTFS
configuration surface is small enough that NO Layer 2 YAML cascade
is needed — operator overrides land on ``GtfsLoaderParams``
directly. Layer 1 vocabularies (TCQSM time windows, NACTO
frequency thresholds, GTFS-spec route_types) are pinned in
``ghsci.loaders.taxonomies.gtfs_vocab``.

Workflow (linear, no cascade):
1. Read each operator-supplied GTFS .zip via ``gtfs_kit.read_feed``.
2. ``compute_stop_stats(dates=[representative_date], headway_start,
   headway_end, split_directions=...)`` — gtfs-kit replaces ~240 LOC
   of legacy custom headway math.
3. When ``split_directions=True`` (the v2 default), aggregate to
   one row per stop by taking the MIN of per-direction mean_headway
   (Conveyal R5 / OpenTripPlanner convention). Operators wanting
   bit-exact GHSCI v0 parity set ``legacy_no_direction_split=True``
   to use the un-split mean_headway directly.
4. Multi-feed: namespace ``stop_id`` as ``{feed_id}:{stop_id}`` and
   concat. R5/OTP convention. No spatial-proximity merge; the
   indicator's 400m buffer naturally unions nearby stops.
5. Emit one ``pt_stop`` point feature per stop with
   ``attributes_json`` carrying full provenance (headway_min,
   threshold_class minutes, route_types observed at this stop,
   agency_ids, feed_id, time_window, interpolated, ...).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from uuid import UUID

import shapely.geometry
import shapely.wkb
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from shapely.geometry.base import BaseGeometry

from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.taxonomies.gtfs_vocab import (
    NACTOFrequencyClass,
    RouteType,
    TCQSMTimeWindow,
    threshold_class_to_minutes,
    time_window_to_hhmm,
)
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    ExternalFileReport,
    LoaderContext,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

_LOG = logging.getLogger("ghsci.loaders.gtfs")

# ---------------------------------------------------------------------
# Loader params + expectations.
# ---------------------------------------------------------------------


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
    paths here before ``source_fingerprint`` runs."""

    fetch_feeds: list[dict[str, Any]] = []
    """Mode B: per-feed ``GtfsFetchSpec`` dicts (provider + feed_id +
    download_url) selected from an aggregator. ``resolve_runtime_params``
    downloads each into ``fetch_cache_dir`` and appends to ``feed_paths``."""

    transitland_api_key: str | None = None
    """Transitland API key — injected by the resolver from
    ``DeploymentConfig.gtfs.transitland_api_key`` (the single config source).
    Required only to fetch Transitland feeds (Mobility Database needs none)."""

    fetch_cache_dir: str | None = None
    """Cross-project cache root for fetched feeds — injected by the
    resolver from ``DeploymentConfig.cache.dir_for("gtfs")``. Required
    when ``fetch_feeds`` is non-empty."""

    representative_date: str
    """``YYYYMMDD`` date used for the headway computation. Required
    (no auto-pick) — the legacy ``get_weekly_extract_start_date``
    heuristic added 100 LOC of magic that v2 deliberately deletes.
    Operators pick a typical service day (typ. midweek Wed) per
    feed; if the feed doesn't run on that date the loader fails
    loud rather than silently using a different one."""

    time_window: TCQSMTimeWindow = "weekday_am_peak"
    """TCQSM time-of-day bucket. Default matches the legacy GHSCI
    v0 paper's chosen window (weekday AM peak 07:00-10:00)."""

    threshold_class: NACTOFrequencyClass = "frequent_20"
    """NACTO frequency-class threshold. Stops with ``headway_min``
    ≤ this many minutes pass the indicator's gate. Default is
    ``frequent_20`` (WHO Healthy Cities lean); set
    ``frequent_30`` for bit-exact Boeing & Higgs (2022) GHSCI v0
    parity."""

    route_types: list[RouteType] | None = None
    """Filter trips to these GTFS route_type codes. ``None``
    (default) keeps all 10 supported types (0/1/2/3/4/5/6/7/11/12)."""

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
    directions aggregation. Restores bit-exact GHSCI v0 paper
    parity (which under-reported headway on bidirectional rail).
    v2 default ``False`` follows Conveyal R5 / OpenTripPlanner
    convention."""

    source_record_ref_prefix: str = "pt_stop"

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
    def _yyyymmdd(cls, value: str) -> str:
        # gtfs-kit consumes 'YYYYMMDD' (no separators); enforce shape
        # at param-time so a typo doesn't surface deep inside
        # compute_stop_stats.
        if len(value) != 8 or not value.isdigit():
            raise ValueError(
                f"representative_date must be 'YYYYMMDD' (8 digits); got {value!r}"
            )
        return value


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
    """``None`` when the stop has zero in-window trips. The
    indicator-side gate naturally drops these via the threshold
    comparison."""
    num_trips: int
    route_types: list[int]
    agency_ids: list[str]
    interpolated: bool
    split_directions: bool | None = None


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
    }


def _stop_record_from_json(d: dict[str, Any]) -> _StopRecord:
    """Inverse of ``_stop_record_to_json`` (cache read-back)."""
    return _StopRecord(
        namespaced_stop_id=d["namespaced_stop_id"],
        feed_id=d["feed_id"],
        raw_stop_id=d["raw_stop_id"],
        geometry=shapely.wkb.loads(bytes.fromhex(d["geometry_wkb_hex"])),
        headway_min=d["headway_min"],
        num_trips=d["num_trips"],
        route_types=d["route_types"],
        agency_ids=d["agency_ids"],
        interpolated=d["interpolated"],
        split_directions=d.get("split_directions"),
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
        so ``source_fingerprint`` + ``derive`` then run exactly as for uploads.

        No-op when there are no ``fetch_feeds``. Runs after the region upstream
        resolves and before ``source_fingerprint`` (mirroring RasterGridLoader).
        The Transitland API key is read from the environment, never from params,
        so it stays out of the idempotency key + lineage. ``force_refresh`` (the
        'refresh sources' apply intent) re-downloads instead of reusing the cache.
        """
        fetch_feeds = params.get("fetch_feeds") or []
        if not fetch_feeds:
            return params
        from ghsci.loaders.builtins._gtfs_fetch import GtfsFetchSpec, fetch_feed

        cache_dir = params.get("fetch_cache_dir")
        if not cache_dir:
            raise ValueError(
                "GtfsLoader fetch requires 'fetch_cache_dir' (injected by the "
                "resolver from DeploymentConfig.cache.dir_for('gtfs')); none provided."
            )
        # Injected by the resolver from DeploymentConfig.gtfs.transitland_api_key
        # (the single config source — no os.environ reach-in here).
        api_key = params.get("transitland_api_key")
        downloaded: list[str] = []
        for entry in fetch_feeds:
            spec = GtfsFetchSpec.model_validate(entry)
            if force_refresh:
                spec = spec.model_copy(update={"force_refetch": True})
            downloaded.append(str(fetch_feed(spec, Path(cache_dir), api_key=api_key)))
        return {
            **params,
            "feed_paths": [*(params.get("feed_paths") or []), *downloaded],
        }

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str:
        """SHA-256 over the bytes of every feed in ``feed_paths`` — the
        runner's idempotency key composes this with params + upstream
        ingestion_run_ids. Without it, the monthly GTFS feed update at
        the same path would reuse a stale ``succeeded`` ingestion_run
        and the old headways would stay in the catalog under wrong
        lineage. The order of feed_paths matters (the resolver passes
        them in operator-config order); reordering produces a
        different fingerprint, which is the correct behavior because
        per-feed namespacing of stop_ids depends on entry order."""
        from ghsci.loaders._fingerprint import sha256_files

        feed_paths = params.get("feed_paths") or []
        if not feed_paths:
            raise ValueError(
                "GtfsLoader.source_fingerprint: feed_paths is empty — "
                "GtfsLoaderParams._at_least_one_feed should have rejected "
                "this at param-parse time",
            )
        # Reject symlinks: the resolver does NOT stage GTFS feeds through the
        # uploads sandbox (no stage_source_file call), so a symlink here could
        # be swapped to point at a different file mid-life and the fingerprint
        # over the target's bytes would silently shift lineage. ``sha256_files``
        # writes a ``b"|"`` separator after each feed, so entry order matters.
        return sha256_files(
            feed_paths,
            reject_symlinks=True,
            error_prefix="GtfsLoader.source_fingerprint: feed",
        )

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
        # fingerprint (feed bytes via ``source_fingerprint`` + stats params +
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
        landing = ac.get_or_build(
            ac.durable_base(ctx, "stats", tier=2) / key[:16],
            ["stop_records.json"],
            _compute,
            force=ctx.force_refresh,
        )
        all_records: list[_StopRecord] = [
            _stop_record_from_json(d)
            for d in json.loads((landing / "stop_records.json").read_text())
        ]

        # Emit one pt_stop feature per stop record.
        threshold_min = threshold_class_to_minutes(params.threshold_class)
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
                    geometry_wkb_hex=shapely.wkb.dumps(rec.geometry).hex().upper(),
                    name=None,
                    source_record_ref=source_record_ref,
                    attributes_json={
                        "stop_id": rec.raw_stop_id,
                        "namespaced_stop_id": rec.namespaced_stop_id,
                        "feed_id": rec.feed_id,
                        "headway_min": rec.headway_min,
                        "num_trips": rec.num_trips,
                        "route_types": rec.route_types,
                        "agency_ids": rec.agency_ids,
                        "interpolated": rec.interpolated,
                        "time_window": params.time_window,
                        "time_window_start": time_start,
                        "time_window_end": time_end,
                        "threshold_class": params.threshold_class,
                        "threshold_min": threshold_min,
                        "representative_date": params.representative_date,
                        "passes_threshold": (
                            rec.headway_min is not None
                            and rec.headway_min <= threshold_min
                        ),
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
        ``_StopRecord`` instances."""
        for feed_path in params.feed_paths:
            yield from self._compute_one_feed(
                feed_path=Path(feed_path),
                params=params,
                region_polygon=region_polygon,
            )

    def _compute_one_feed(
        self,
        *,
        feed_path: Path,
        params: GtfsLoaderParams,
        region_polygon: BaseGeometry,
    ) -> Iterable[_StopRecord]:
        """Per-feed compute path. Held in its own method as a test
        seam: unit tests monkeypatch this to inject pre-built
        ``_StopRecord`` lists without exercising gtfs-kit."""
        import gtfs_kit as gk

        feed_id = feed_path.stem  # e.g. "gtfs_es_las_palmas_..."
        feed = gk.read_feed(feed_path, dist_units="km")

        # Apply route_type / agency_id filters.
        if params.route_types is not None:
            feed = feed.restrict_to_routes(
                route_ids=feed.routes[
                    feed.routes["route_type"].isin(params.route_types)
                ]["route_id"].tolist()
            )
        if params.agency_ids is not None and "agency_id" in feed.routes.columns:
            feed = feed.restrict_to_agencies(agency_ids=params.agency_ids)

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

        # Headway computation.
        time_start, time_end = time_window_to_hhmm(params.time_window)
        split_directions = (
            not params.legacy_no_direction_split
            and _feed_has_usable_direction_ids(feed, params.representative_date)
        )
        if not params.legacy_no_direction_split and not split_directions:
            _LOG.warning(
                "GTFS feed %s has no usable direction_id values for %s; "
                "computing stop headways without direction split.",
                feed_path,
                params.representative_date,
            )
        try:
            stats = feed.compute_stop_stats(
                dates=[params.representative_date],
                headway_start_time=time_start,
                headway_end_time=time_end,
                split_directions=split_directions,
            )
        except Exception as exc:
            raise ValueError(
                f"GtfsLoader: gtfs-kit compute_stop_stats failed on "
                f"feed {feed_path!s} for date "
                f"{params.representative_date!r}: {type(exc).__name__}: "
                f"{exc}"
            ) from exc

        # Per-direction split → aggregate mean_headway to one row per
        # stop by taking MIN across directions (Conveyal R5 /
        # OpenTripPlanner convention).
        if split_directions and "direction_id" in stats.columns:
            stats = stats.groupby("stop_id", as_index=False).agg(
                mean_headway=("mean_headway", "min"),
            )
        elif "mean_headway" in stats.columns:
            stats = stats[["stop_id", "mean_headway"]].copy()
        else:
            stats = stats.assign(mean_headway=None)[["stop_id", "mean_headway"]]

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
        in_window_counts = _compute_in_window_trip_counts(
            feed=feed,
            representative_date=params.representative_date,
            time_start=time_start,
            time_end=time_end,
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
        stops_df = feed.stops
        for _, row in stops_df.iterrows():
            stop_id = str(row["stop_id"])
            if stop_id not in served_stops:
                continue
            geom = shapely.geometry.Point(row["stop_lon"], row["stop_lat"])
            if not region_polygon.intersects(geom):
                continue
            namespaced = f"{feed_id}:{stop_id}"
            stop_stats_row = stats[stats["stop_id"].astype(str) == stop_id]
            headway_min: float | None = None
            if not stop_stats_row.empty:
                hw = stop_stats_row["mean_headway"].iloc[0]
                if hw == hw:  # not NaN
                    headway_min = float(hw)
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
                split_directions=split_directions,
            )


def _feed_has_usable_direction_ids(feed: Any, representative_date: str) -> bool:
    """Whether ``compute_stop_stats(split_directions=True)`` is safe.

    Real-world GTFS feeds often omit ``direction_id`` or leave it blank for every
    active trip. gtfs-kit raises in that case, but the feed is still useful for
    stop/headway inventory without direction splitting.
    """
    trips = getattr(feed, "trips", None)
    if trips is None or trips.empty or "direction_id" not in trips.columns:
        return False

    relevant = trips
    if "service_id" in trips.columns:
        try:
            active_services = feed.get_active_services(representative_date)
        except Exception:
            active_services = _active_services_fallback(feed, representative_date)
        if active_services is None or len(active_services) == 0:
            return False
        relevant = trips[trips["service_id"].isin(active_services)]
        if relevant.empty:
            return False

    values = relevant["direction_id"].dropna().astype(str).str.strip()
    return bool(values.ne("").any())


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
    has_arrival = "arrival_time" in st.columns
    has_departure = "departure_time" in st.columns
    # Codex M9 round-5 #1 (MEDIUM): real-world feeds sometimes drop
    # one of the optional time columns entirely (schema drift on
    # older or hand-curated feeds). Guard column-existence before
    # indexing — without this, ``st["arrival_time"]`` raises
    # KeyError and turns a degraded feed into a hard import
    # failure instead of degrading gracefully.
    if not has_arrival and not has_departure:
        # Truly malformed feed (no time columns at all). Let
        # downstream gtfs-kit raise its own error rather than
        # synthesizing values.
        return feed
    new_st = st.copy()
    if has_arrival and has_departure:
        if (
            not new_st["arrival_time"].isna().any()
            and not new_st["departure_time"].isna().any()
        ):
            return feed  # nothing to fill
        new_st["departure_time"] = new_st["departure_time"].fillna(
            new_st["arrival_time"]
        )
        new_st["arrival_time"] = new_st["arrival_time"].fillna(new_st["departure_time"])
    elif has_arrival:
        # departure_time column missing → mirror arrival_time into it.
        new_st["departure_time"] = new_st["arrival_time"]
    else:
        # arrival_time column missing → mirror departure_time into it.
        new_st["arrival_time"] = new_st["departure_time"]
    new_feed = feed.copy()
    new_feed.stop_times = new_st
    return new_feed


def _compute_in_window_trip_counts(
    *,
    feed: Any,
    representative_date: str,
    time_start: str,
    time_end: str,
) -> dict[str, int]:
    """Per-stop count of trips whose service is active on
    ``representative_date`` AND whose departure_time at the stop
    falls within ``[time_start, time_end)``.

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
    import pandas as pd

    try:
        active_services = feed.get_active_services(representative_date)
    except Exception:
        # Fallback: union calendar + calendar_dates manually.
        active_services = _active_services_fallback(feed, representative_date)
    if active_services is None or len(active_services) == 0:
        return {}
    trips_today = feed.trips[feed.trips["service_id"].isin(active_services)]
    if trips_today.empty:
        return {}
    st = feed.stop_times[feed.stop_times["trip_id"].isin(trips_today["trip_id"])]
    if st.empty:
        return {}
    # GTFS spec: ``departure_time`` and ``arrival_time`` are equivalent
    # fallbacks for each other when one is missing. The window
    # filter must respect that or it silently drops stops where the
    # feed populated ``arrival_time`` but left ``departure_time``
    # blank (legitimate per spec; common in older feeds). Codex
    # M9 round-3 #1 (MEDIUM): the prior version filtered only on
    # ``departure_time`` and would have under-reported transit
    # inventory on such feeds. ``compute_stop_stats`` already does
    # the right thing internally; this helper must match.
    effective_time = st["departure_time"].fillna(st["arrival_time"])
    # Compare as seconds-since-midnight rather than as strings: a feed with
    # non-zero-padded times ("9:30:00") sorts lexicographically wrong against
    # a padded window bound ("10:00:00"). ``pd.to_timedelta`` also handles
    # GTFS >24h times ("25:00:00").
    eff_secs = pd.to_timedelta(effective_time, errors="coerce").dt.total_seconds()
    start_secs = pd.to_timedelta(time_start).total_seconds()
    end_secs = pd.to_timedelta(time_end).total_seconds()
    in_window = st[(eff_secs >= start_secs) & (eff_secs < end_secs)]
    if in_window.empty:
        return {}
    counts = in_window.groupby("stop_id").size()
    return {str(sid): int(count) for sid, count in counts.items()}


def _active_services_fallback(feed: Any, date: str) -> list[str]:
    """Compute active service_ids on ``date`` (YYYYMMDD) when
    ``feed.get_active_services`` isn't available. Honors both
    ``calendar.txt`` (weekday flags + start_date/end_date range)
    and ``calendar_dates.txt`` (date-specific add/remove via
    exception_type 1/2)."""
    from datetime import datetime

    services: set[str] = set()
    target = datetime.strptime(date, "%Y%m%d")
    weekday = target.strftime("%A").lower()
    cal = getattr(feed, "calendar", None)
    if cal is not None and not cal.empty and weekday in cal.columns:
        active = cal[
            (cal[weekday] == 1)
            & (cal["start_date"].astype(str) <= date)
            & (cal["end_date"].astype(str) >= date)
        ]
        services.update(active["service_id"].astype(str).tolist())
    cal_dates = getattr(feed, "calendar_dates", None)
    if cal_dates is not None and not cal_dates.empty:
        on_date = cal_dates[cal_dates["date"].astype(str) == date]
        for _, row in on_date.iterrows():
            sid = str(row["service_id"])
            if int(row["exception_type"]) == 1:
                services.add(sid)
            elif int(row["exception_type"]) == 2:
                services.discard(sid)
    return list(services)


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

    # Convert HH:MM:SS strings (possibly >24h) to timedelta seconds.
    def _to_seconds(s: pd.Series) -> pd.Series:
        return pd.to_timedelta(s, errors="coerce").dt.total_seconds()

    def _from_seconds(secs: pd.Series) -> pd.Series:
        # Format back to HH:MM:SS allowing >24h per GTFS spec.
        return secs.apply(
            lambda x: (
                f"{int(x // 3600):02d}:{int((x % 3600) // 60):02d}:{int(x % 60):02d}"
                if x == x
                else None
            )
        )

    a = _to_seconds(st["arrival_time"])
    d = _to_seconds(st["departure_time"])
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
    if "stop_times" not in dir(feed) or feed.stop_times is None:
        return {}
    st_trips = feed.stop_times[["stop_id", "trip_id"]].drop_duplicates()
    trips = feed.trips[["trip_id", "route_id"]]
    routes_cols = [
        c for c in ("route_id", "route_type", "agency_id") if c in feed.routes.columns
    ]
    routes = feed.routes[routes_cols]
    joined = st_trips.merge(trips, on="trip_id", how="left").merge(
        routes, on="route_id", how="left"
    )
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
