"""Tier 2 — GtfsLoader params + emission seam.

Heavy gtfs-kit interaction lives in
``tests/contract/test_gtfs_loader_contract.py``; here we exercise
params validation, the feature-emission shape, and the
``_compute_one_feed`` monkeypatch seam."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd
import pytest
import shapely.geometry as sg
import shapely.wkb
from pydantic import ValidationError
from shapely.geometry.base import BaseGeometry

from ghsci.loaders.builtins._gtfs_fetch import GtfsFeedRefused
from ghsci.loaders.builtins.gtfs import (
    GtfsExpectations,
    GtfsLoader,
    GtfsLoaderParams,
    _feed_has_usable_direction_ids_across,
    _StopRecord,
    analysis_dates,
    effective_service_days,
)
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.taxonomies.gtfs_vocab import (
    TimeOfDayWindow,
    time_window_to_hhmm,
    time_window_to_json,
)
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)

# ---------------------------------------------------------------------
# Params validation.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_params_require_at_least_one_feed_path() -> None:
    with pytest.raises(ValidationError):
        GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[],
            representative_date="20240117",
        )


@pytest.mark.unit
def test_params_reject_malformed_representative_date() -> None:
    with pytest.raises(ValidationError):
        GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=["x.zip"],
            representative_date="2024-01-17",  # has separators
        )
    with pytest.raises(ValidationError):
        GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=["x.zip"],
            representative_date="abc",
        )


@pytest.mark.unit
def test_params_accept_known_route_types() -> None:
    p = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["x.zip"],
        representative_date="20240117",
        route_types=[0, 1, 3],  # Tram + Subway + Bus
    )
    assert p.route_types == [0, 1, 3]


@pytest.mark.unit
def test_params_reject_unknown_route_type() -> None:
    """GTFS spec extends route_type to 100-1700 (agency-specific) but
    v1 only ships 0/1/2/3/4/5/6/7/11/12. A typo (e.g. 8) MUST raise."""
    with pytest.raises(ValidationError):
        GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=["x.zip"],
            representative_date="20240117",
            route_types=[8],
        )


@pytest.mark.unit
def test_params_reject_a_frequency_threshold_knob() -> None:
    """This loader has NO frequency cutoff, and a config carrying one must fail LOUDLY
    rather than be ignored.

    ``threshold_class`` used to be a param here. It was a no-op: the loader must emit
    every stop (``sp_distance_pt_gtfs_any_m`` needs them all), and the producers that gate on
    frequency (``sp_distance_pt_gtfs_freq_{20,30}_m``) read ``headway_min`` against
    their own slug-encoded cutoff — they never looked at it. Setting ``frequent_30`` to
    reproduce Boeing & Higgs (2022) changed no indicator, anywhere, while the spec said it
    would "pass the indicator gate".

    ``extra="forbid"`` now rejects it by name. That is the point: the failure mode we
    removed was silence, so the replacement must not be a silent ignore."""
    with pytest.raises(ValidationError, match="threshold_class"):
        GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=["x.zip"],
            representative_date="20240117",
            threshold_class="frequent_30",  # type: ignore[call-arg]
        )


# ---- The temporal reduction: three orthogonal, OPEN knobs -------------
#
# ``time_window`` (which hours), ``date_range`` (which dates), ``service_days``
# (which weekdays). Each is an open value space — a named TCQSM bucket is
# shorthand for a band, never the only band. The tests below lock the three
# defects an adversarial review found, each of which fails SILENTLY:
#
#   A  a wrap-around band (22:00→06:00) matches nothing in gtfs-kit, so every
#      stop gets a null headway while the served-stop gate still admits them;
#   B  an explicit band is a Pydantic model, and the DuckDB adapter serialises
#      feature attributes with a plain json.dumps → TypeError on every apply;
#   C  a day-scoped preset must imply its day, or `saturday_daytime` silently
#      measures Mon–Fri (a ~2x wrong answer: 27.8 vs 15.4 min on Las Palmas).


def _params(**kw: Any) -> GtfsLoaderParams:
    kw.setdefault("representative_date", "20230419")  # a Wednesday
    return GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["x.zip"],
        **kw,
    )


def _bare_zip(path: Path) -> None:
    """A zip with just the headers the size guard and the area cut read."""
    with ZipFile(path, "w") as zf:
        zf.writestr("stops.txt", "stop_id,stop_lat,stop_lon\n")
        zf.writestr(
            "stop_times.txt",
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n",
        )


def _stub_gtfs_kit(monkeypatch: pytest.MonkeyPatch, feed: Any) -> None:
    """Install a gtfs-kit test double that stubs ``read_feed`` but keeps the REAL
    ``helpers.timestr_to_seconds_0``.

    ``_gtfs_calendar.engine_unparseable_times`` parses feed times with the engine's own
    function on purpose — validating with ``pd.to_timedelta`` instead is exactly what
    shipped a silent-null-headway bug (pandas' grammar is wider than gtfs-kit's). So a
    double that provides only ``read_feed`` breaks the import, and papering over that in
    the production code would re-open the hole. Make the double faithful instead."""
    import gtfs_kit.helpers as real_helpers

    monkeypatch.setitem(
        sys.modules,
        "gtfs_kit",
        SimpleNamespace(read_feed=lambda path, dist_units: feed, helpers=real_helpers),
    )
    monkeypatch.setitem(sys.modules, "gtfs_kit.helpers", real_helpers)


@pytest.mark.unit
def test_analysis_dates_defaults_to_the_representative_day_alone() -> None:
    assert analysis_dates(_params()) == ["20230419"]


@pytest.mark.unit
def test_analysis_dates_over_a_range_is_weekdays_only_and_end_exclusive() -> None:
    # Wed 2023-04-05 .. Wed 2023-04-12 exclusive → Apr 5,6,7 (Wed/Thu/Fri),
    # then 10,11 (Mon/Tue). Sat 8th + Sun 9th excluded; the 12th excluded.
    assert analysis_dates(
        _params(representative_date="20230405", date_range=("20230405", "20230412"))
    ) == [
        "20230405",
        "20230406",
        "20230407",
        "20230410",
        "20230411",
    ]


@pytest.mark.unit
def test_analysis_dates_matches_the_las_palmas_legacy_window() -> None:
    """The legacy Las Palmas config's 20230405-20230605 window. 43 weekdays —
    the bundled example pins exactly this, so a regression here silently
    re-times every GTFS headway in the shipped example."""
    dates = analysis_dates(_params(date_range=("20230405", "20230605")))
    assert len(dates) == 43
    assert dates[0] == "20230405"
    assert dates[-1] == "20230602"  # Fri; the 5th of June is excluded
    assert all(
        datetime.strptime(d, "%Y%m%d").weekday() < 5  # noqa: PLR2004
        for d in dates
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_range",
    [
        ("20230605", "20230405"),  # inverted → empty
        ("20230408", "20230410"),  # Sat+Sun only → no weekday
        ("2023-04-05", "2023-06-05"),  # malformed (separators)
    ],
)
def test_params_reject_a_date_range_with_no_weekday(
    bad_range: tuple[str, str],
) -> None:
    """A range that reduces to nothing would average over an empty set and
    emit null headways for every stop. Fail at param time, not deep in gtfs-kit."""
    with pytest.raises(ValidationError):
        _params(date_range=bad_range)


# ---- A. A wrapped band silently zeroes the data -----------------------


@pytest.mark.unit
def test_a_wrapped_time_window_is_rejected() -> None:
    """THE defect that would have shipped. gtfs-kit's compute_stop_stats filters
    ``start <= t <= end`` (gtfs_kit/stops.py), so a wrapped band matches NOTHING —
    yet the served-stop gate still admits stops (567 of them on the Las Palmas
    feed). Result: every stop persists with a NULL headway, `pt_gtfs_any` looks
    normal, and `pt_gtfs_freq_20/30` silently read 0% access. Fail loud instead."""
    with pytest.raises(ValidationError, match="must be after start"):
        _params(time_window={"start": "22:00:00", "end": "06:00:00"})


@pytest.mark.unit
@pytest.mark.parametrize("bad", ["7h", "0", "1 day", "07:00:00.5", "07:00"])
def test_a_band_the_headway_engine_cannot_parse_is_rejected(bad: str) -> None:
    """The SAME silent-zero class as a wrapped window, and the one an earlier revision
    shipped. gtfs-kit reads times with ``int(HH):int(MM):int(SS)`` and yields NaN for
    anything else; ``pd.to_timedelta``'s grammar is strictly WIDER and accepts every
    string here — ``"07:00:00.5"`` even LOOKS like a time. Validating with pandas admits
    bands the engine cannot read: no departures match, every stop gets a null headway,
    and the indicators report 0% frequent-service access with no error at all.

    The validator therefore parses with the ENGINE'S OWN function, so the two cannot
    diverge. This test is the guard on that."""
    from gtfs_kit.helpers import timestr_to_seconds_0

    assert pd.isna(timestr_to_seconds_0(bad)), f"{bad!r} would now be engine-parseable"
    with pytest.raises(ValidationError):
        _params(time_window={"start": bad, "end": "23:59:59"})
    with pytest.raises(ValidationError):
        _params(time_window={"start": "00:00:00", "end": bad})


@pytest.mark.unit
def test_a_backwards_date_range_says_so() -> None:
    """It used to blame the weekday filter and end-exclusivity for a range that is simply
    reversed, sending the reader off to debug the wrong thing."""
    with pytest.raises(ValidationError, match="runs backwards"):
        _params(date_range=("20230605", "20230405"))


@pytest.mark.unit
def test_a_cross_midnight_band_uses_gtfs_over_24h_notation() -> None:
    """The correct way to say "22:00 to 06:00" — and exactly how the
    ``weekday_night`` TCQSM preset is already encoded."""
    assert time_window_to_hhmm(TimeOfDayWindow(start="22:00:00", end="30:00:00")) == (
        "22:00:00",
        "30:00:00",
    )
    assert time_window_to_hhmm("weekday_night") == ("22:00:00", "30:00:00")


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad",
    [
        {"start": "07:00:00", "end": "07:00:00"},  # zero-width
        {"start": "07:00:00", "end": "not a time"},  # garbage
        {"start": "07:00:00"},  # half-built
    ],
)
def test_params_reject_a_malformed_explicit_band(bad: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        _params(time_window=bad)


@pytest.mark.unit
def test_a_one_digit_hour_is_accepted_and_padded() -> None:
    """GTFS permits "9:30:00" (H:MM:SS); it is stored as "09:30:00", since the
    legacy counter compares times as text and "9:30:00" sorts after "19:00:00"."""
    assert time_window_to_hhmm(TimeOfDayWindow(start="9:30:00", end="19:00:00")) == (
        "09:30:00",
        "19:00:00",
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "bound",
    [
        " 07:00:00",
        "07:00:00 ",
        "+7:00:00",
        "-1:00:00",
        "07:75:00",
        "07:00:60",
        "\uff10\uff17:00:00",
        "7:0:00",
    ],
)
def test_a_bound_that_is_not_hh_mm_ss_is_refused(bound: str) -> None:
    """GTFS Time is HH:MM:SS (H:MM:SS accepted): no sign, no space, minutes and
    seconds 00-59, ASCII digits. gtfs-kit's int() parser takes all of these."""
    with pytest.raises(ValidationError):
        TimeOfDayWindow(start=bound, end="19:00:00")


# ---- The open value space: preset and explicit are ONE code path ------


@pytest.mark.unit
def test_an_explicit_band_and_its_equivalent_preset_resolve_identically() -> None:
    """A preset is shorthand FOR a band, not a separate mechanism. If these ever
    diverge, the vocabulary has become a second implementation."""
    explicit = TimeOfDayWindow(start="07:00:00", end="10:00:00")
    assert time_window_to_hhmm(explicit) == time_window_to_hhmm("weekday_am_peak")


@pytest.mark.unit
def test_an_arbitrary_band_no_preset_names_is_expressible() -> None:
    """The whole point: a city measuring 06:30-20:00 must not need a code change.
    (This is what the closed Literal made impossible.)"""
    p = _params(time_window={"start": "06:30:00", "end": "20:00:00"})
    assert time_window_to_hhmm(p.time_window) == ("06:30:00", "20:00:00")


# ---- C. A day-scoped preset must imply its day ------------------------


@pytest.mark.unit
def test_saturday_preset_alone_analyses_saturdays_not_weekdays() -> None:
    """THE regression this whole field exists for — and the test my own first fix
    would have failed. A TCQSM bucket is day-scoped by construction, so
    ``saturday_daytime`` must yield SATURDAYS with no second knob set.

    Before: it returned 43 Mon-Fri dates and measured WEEKDAY service under a
    Saturday label — a ~2x wrong answer on Las Palmas (27.8 vs 15.4 min median
    headway). Adding a `service_days` knob that DEFAULTS to Mon-Fri would only
    have relocated the footgun."""
    dates = analysis_dates(
        _params(
            representative_date="20230422",  # a Saturday
            date_range=("20230405", "20230605"),
            time_window="saturday_daytime",
        )
    )
    assert dates, "a Saturday window must not reduce to nothing"
    assert all(datetime.strptime(d, "%Y%m%d").weekday() == 5 for d in dates)  # noqa: PLR2004


@pytest.mark.unit
def test_explicit_service_days_override_the_preset_implication() -> None:
    """The two axes stay independent: the preset supplies a DEFAULT day, not a
    constraint. An operator wanting an all-week average says so."""
    dates = analysis_dates(
        _params(
            representative_date="20230408",  # Saturday
            date_range=("20230405", "20230412"),
            time_window="saturday_daytime",
            service_days=("saturday", "sunday"),
        )
    )
    assert [datetime.strptime(d, "%Y%m%d").weekday() for d in dates] == [5, 6]


@pytest.mark.unit
def test_an_explicit_band_defaults_to_weekdays() -> None:
    """An explicit band names no day, so it takes the standard service-frequency
    convention (and v0's ``dow``): Mon-Fri."""
    p = _params(time_window={"start": "06:30:00", "end": "20:00:00"})
    assert effective_service_days(p) == (
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
    )


@pytest.mark.unit
def test_representative_date_must_fall_on_an_analysed_day() -> None:
    """A Saturday analysis whose representative date is a Wednesday names a day it does
    not measure: the two are bound rather than left implicit."""
    with pytest.raises(ValidationError, match="not among the service days"):
        _params(representative_date="20230419", time_window="saturday_daytime")


@pytest.mark.unit
def test_params_reject_empty_service_days() -> None:
    with pytest.raises(ValidationError):
        _params(service_days=())


# ---- B. An explicit band must survive persistence ---------------------


@pytest.mark.unit
def test_an_explicit_band_is_json_serialisable_for_feature_attributes() -> None:
    """``GtfsLoader`` writes ``time_window`` into ``curated.feature.attributes_json``,
    and the DuckDB adapter serialises attributes with a PLAIN ``json.dumps`` —
    which cannot encode a Pydantic model. Persisting the band raw raised
    ``TypeError: Object of type TimeOfDayWindow is not JSON serializable`` and
    killed every apply. ``time_window_to_json`` is the fix."""
    explicit = TimeOfDayWindow(start="06:30:00", end="20:00:00")
    assert json.loads(json.dumps({"tw": time_window_to_json(explicit)})) == {
        "tw": {"start": "06:30:00", "end": "20:00:00"}
    }
    # A preset stays a plain string — no gratuitous shape change.
    assert json.dumps({"tw": time_window_to_json("weekday_am_peak")})


@pytest.mark.unit
def test_the_window_union_round_trips_through_a_json_config_snapshot() -> None:
    """``SourceSelection.params`` is frozen into an immutable JSON snapshot. Both
    branches must survive dump→load, and the union must not confuse them."""
    for raw in ("weekday_am_peak", {"start": "06:30:00", "end": "20:00:00"}):
        p = _params(time_window=raw)
        back = GtfsLoaderParams.model_validate(p.model_dump(mode="json"))
        assert back.time_window == p.time_window
    with pytest.raises(ValidationError):
        _params(time_window="not_a_preset")


@pytest.mark.unit
def test_params_default_window_is_weekday_am_peak_07_to_10() -> None:
    p = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["x.zip"],
        representative_date="20240117",
    )
    assert p.time_window == "weekday_am_peak"
    start, end = time_window_to_hhmm(p.time_window)
    assert start == "07:00:00"
    assert end == "10:00:00"


@pytest.mark.unit
def test_legacy_v0_parity_is_one_param_override() -> None:
    """``legacy_no_direction_split`` is a single param, no YAML overlay file. It pools the
    directions; it is NOT legacy parity (legacy keeps the lowest direction too).

    It used to read "two overrides: ``frequent_30`` + ``legacy_no_direction_split``". The
    first was never load-bearing — v0's 30-minute class is the
    ``pct_access_500m_pt_gtfs_freq_30_score`` grid INDICATOR, computed from routing, which needs
    no loader knob to exist."""
    p = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["x.zip"],
        representative_date="20240117",
        legacy_no_direction_split=True,
    )
    assert p.legacy_no_direction_split is True


# ---------------------------------------------------------------------
# derive() seam tests — monkeypatch _compute_one_feed to inject
# synthetic _StopRecord lists.
# ---------------------------------------------------------------------


def _make_region_upstream(aoi: BaseGeometry) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    feat = FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="region",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(aoi).hex().upper(),
        name=None,
        source_record_ref="project_region",
        attributes_json={},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=feat.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [feat]},
    )


def _make_ctx(*, params: dict[str, Any], tmp_path: Path) -> LoaderContext:
    # The stubbed compute never reads the feeds, but the loader hashes each file
    # (to read a duplicate once): give each path a file of its own bytes.
    for path in map(Path, params.get("feed_paths") or []):
        if not path.exists():
            path.write_bytes(path.name.encode())
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=params,
        started_at=datetime.now(UTC),
    )


def _stop(
    *,
    feed_id: str,
    raw_id: str,
    lon: float,
    lat: float,
    headway: float | None,
    rt: list[int] | None = None,
) -> _StopRecord:
    return _StopRecord(
        namespaced_stop_id=f"{feed_id}:{raw_id}",
        feed_id=feed_id,
        raw_stop_id=raw_id,
        geometry=sg.Point(lon, lat),
        headway_min=headway,
        num_trips=10,
        route_types=rt or [3],
        agency_ids=["agency_1"],
        interpolated=False,
    )


@pytest.fixture
def patched_loader(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[GtfsLoader, list[_StopRecord]]:
    """Inject a fixed list of _StopRecord into _compute_one_feed so
    derive() can be exercised without gtfs-kit / a real .zip."""
    inject: list[_StopRecord] = []

    def _fake_compute(
        self: GtfsLoader,
        *,
        feed_path: Path,
        params: GtfsLoaderParams,
        region_polygon: BaseGeometry,
    ) -> list[_StopRecord]:
        return [s for s in inject if s.feed_id == feed_path.stem]

    monkeypatch.setattr(GtfsLoader, "_compute_one_feed", _fake_compute)
    return GtfsLoader(), inject


@pytest.mark.unit
def test_derive_emits_one_feature_per_stop_with_full_provenance(
    patched_loader: tuple[GtfsLoader, list[_StopRecord]], tmp_path: Path
) -> None:
    loader, inject = patched_loader
    inject.append(
        _stop(feed_id="feed_a", raw_id="S1", lon=12.5, lat=45.0, headway=12.5)
    )
    inject.append(
        _stop(feed_id="feed_a", raw_id="S2", lon=12.51, lat=45.0, headway=25.0)
    )

    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    ctx = _make_ctx(
        params=GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(tmp_path / "feed_a.zip")],
            representative_date="20240117",
        ).model_dump(),
        tmp_path=tmp_path,
    )
    batch = loader.derive(ctx, {"region": region_upstream})
    assert len(batch.features) == 2

    by_stop = {f.attributes_json["stop_id"]: f for f in batch.features}
    s1 = by_stop["S1"]
    s2 = by_stop["S2"]

    # Headway recorded — the DATUM. Both stops are emitted; the 25-min one is NOT
    # filtered out, because the loader applies no frequency cutoff.
    assert s1.attributes_json["headway_min"] == 12.5
    assert s2.attributes_json["headway_min"] == 25.0

    # ...and no cutoff is recorded either. A frequency threshold is a VIEW of the
    # headway, owned by the consumer (the headway_le_{20,30} producers gate on their own
    # slug-encoded cutoff; the map classifies client-side). Asserted as ABSENT so the
    # no-op knob cannot creep back: it read as if it drove those indicators and never did.
    for key in ("threshold_class", "threshold_min", "passes_threshold"):
        assert key not in s1.attributes_json
        assert key not in s2.attributes_json

    # Provenance: time_window, representative_date, split_directions,
    # namespaced_stop_id all flow through.
    assert s1.attributes_json["time_window"] == "weekday_am_peak"
    assert s1.attributes_json["time_window_start"] == "07:00:00"
    assert s1.attributes_json["time_window_end"] == "10:00:00"
    assert s1.attributes_json["representative_date"] == "20240117"
    assert s1.attributes_json["split_directions"] is True
    assert s1.attributes_json["namespaced_stop_id"] == "feed_a:S1"
    assert s1.attributes_json["feed_id"] == "feed_a"


@pytest.mark.unit
def test_legacy_no_direction_split_records_split_false(
    patched_loader: tuple[GtfsLoader, list[_StopRecord]], tmp_path: Path
) -> None:
    loader, inject = patched_loader
    inject.append(
        _stop(feed_id="feed_a", raw_id="S1", lon=12.5, lat=45.0, headway=15.0)
    )

    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    ctx = _make_ctx(
        params=GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(tmp_path / "feed_a.zip")],
            representative_date="20240117",
            legacy_no_direction_split=True,
        ).model_dump(),
        tmp_path=tmp_path,
    )
    batch = loader.derive(ctx, {"region": region_upstream})
    [f] = batch.features
    assert f.attributes_json["split_directions"] is False


@pytest.mark.unit
def test_an_infrequent_stop_is_still_emitted_with_its_headway(
    patched_loader: tuple[GtfsLoader, list[_StopRecord]], tmp_path: Path
) -> None:
    """The loader NEVER drops a stop for being infrequent. A 90-minute-headway stop is
    emitted like any other, carrying its headway.

    This is what makes the consumer-owned threshold work: ``sp_distance_pt_gtfs_any_m``
    measures distance to ANY stop and needs this one, while the
    ``headway_le_{20,30}`` producers exclude it on their own. A loader-side cutoff could
    only ever have deleted rows the indicators need — which is the deeper reason the old
    ``threshold_class`` never gated anything, and could not have."""
    loader, inject = patched_loader
    inject.append(
        _stop(feed_id="feed_a", raw_id="S1", lon=12.5, lat=45.0, headway=90.0)
    )
    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    ctx = _make_ctx(
        params=GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(tmp_path / "feed_a.zip")],
            representative_date="20240117",
        ).model_dump(),
        tmp_path=tmp_path,
    )
    [f] = loader.derive(ctx, {"region": region_upstream}).features
    assert f.attributes_json["headway_min"] == 90.0


@pytest.mark.unit
def test_multi_feed_stops_get_namespaced_stop_ids(
    patched_loader: tuple[GtfsLoader, list[_StopRecord]], tmp_path: Path
) -> None:
    """R5/OTP convention: the same numeric stop_id can appear in
    different feeds; namespacing as ``{feed_id}:{stop_id}`` keeps
    them distinct in the curated table."""
    loader, inject = patched_loader
    inject.append(_stop(feed_id="metro", raw_id="S1", lon=12.5, lat=45.0, headway=10.0))
    inject.append(_stop(feed_id="bus", raw_id="S1", lon=12.51, lat=45.0, headway=15.0))
    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    ctx = _make_ctx(
        params=GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(tmp_path / "metro.zip"), str(tmp_path / "bus.zip")],
            representative_date="20240117",
        ).model_dump(),
        tmp_path=tmp_path,
    )
    batch = loader.derive(ctx, {"region": region_upstream})
    namespaced = {f.attributes_json["namespaced_stop_id"] for f in batch.features}
    assert namespaced == {"metro:S1", "bus:S1"}
    # The two features are also distinct in the curated.feature key
    # (different source_record_ref → different feature_id).
    refs = {f.source_record_ref for f in batch.features}
    assert len(refs) == 2
    ids = {f.id for f in batch.features}
    assert len(ids) == 2


@pytest.mark.unit
def test_stop_with_no_in_window_trips_records_a_null_headway(
    patched_loader: tuple[GtfsLoader, list[_StopRecord]], tmp_path: Path
) -> None:
    """Zero in-window trips → ``headway_min=None``. The stop is still emitted (it exists,
    and ``sp_distance_pt_gtfs_any_m`` counts it) — it simply has no measured headway.

    The invariant that a null headway must NOT read as a *good* one (an "infinite" headway
    is the worst case, not the best) now lives where the cutoff lives: the indicator
    predicate. See ``test_predicate_headway_le_excludes_null_and_above``."""
    loader, inject = patched_loader
    inject.append(
        _stop(feed_id="feed_a", raw_id="S1", lon=12.5, lat=45.0, headway=None)
    )
    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    ctx = _make_ctx(
        params=GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(tmp_path / "feed_a.zip")],
            representative_date="20240117",
        ).model_dump(),
        tmp_path=tmp_path,
    )
    [f] = loader.derive(ctx, {"region": region_upstream}).features
    assert f.attributes_json["headway_min"] is None


@pytest.mark.unit
def test_expectations_default_min_features_zero() -> None:
    """Synthetic feeds may produce zero in-window stops; default
    expects 0. Real-city applies tighten via project config."""
    e = GtfsExpectations()
    assert e.expected_min_features == 0


# ---------------------------------------------------------------------
# direction_id fallback for messy real-world feeds.
# ---------------------------------------------------------------------


class _DirectionFeed:
    def __init__(
        self, direction_values: list[Any], active_services: list[str] | None = None
    ) -> None:
        import pandas as pd

        self.trips = pd.DataFrame(
            {
                "service_id": ["svc"] * len(direction_values),
                "trip_id": [f"t{i}" for i in range(len(direction_values))],
                "route_id": ["r"] * len(direction_values),
                "direction_id": direction_values,
            }
        )
        self._active_services = (
            active_services if active_services is not None else ["svc"]
        )

    def get_active_services(self, date: str) -> list[str]:
        return self._active_services


@pytest.mark.unit
def test_feed_has_usable_direction_ids_requires_the_field_on_every_active_trip() -> (
    None
):
    """This used to assert ``[None, "1"] -> True`` — the "ANY non-blank is enough" rule.
    That rule was silently losing stops: when splitting, gtfs-kit DISCARDS null-direction
    trips (``f.loc[lambda x: x.direction_id.notnull()]``), so one route populating the
    field was enough to throw away every trip on the routes that did not. Measured on a
    synthetic feed with two IDENTICALLY-served routes, the blank route's stop did not
    merely lose its headway — it vanished from the output entirely.

    The rule is now "EVERY active trip". That costs the direction split for a partially
    populated feed (headway pooled across directions instead of min-per-direction) but
    loses no stops. A methodology change beats a data loss."""
    import pandas as pd

    # Entirely blank -> no split (gtfs-kit raises outright).
    feed = _DirectionFeed([None, pd.NA, ""])
    assert _feed_has_usable_direction_ids_across(feed, ["20240117"]) is False

    # PARTIALLY populated -> no split. The flipped assertion, and the whole point.
    feed = _DirectionFeed([None, "1"])
    assert _feed_has_usable_direction_ids_across(feed, ["20240117"]) is False

    # Fully populated -> splitting is safe.
    feed = _DirectionFeed(["0", "1"])
    assert _feed_has_usable_direction_ids_across(feed, ["20240117"]) is True

    # No active service that day -> nothing to split.
    feed = _DirectionFeed(["1"], active_services=[])
    assert _feed_has_usable_direction_ids_across(feed, ["20240117"]) is False


@pytest.mark.unit
def test_feed_has_usable_direction_ids_handles_missing_column() -> None:
    import pandas as pd

    feed = SimpleNamespace(
        trips=pd.DataFrame(
            {"service_id": ["svc"], "trip_id": ["t1"], "route_id": ["r"]}
        ),
        get_active_services=lambda date: ["svc"],
    )
    assert _feed_has_usable_direction_ids_across(feed, ["20240117"]) is False


@pytest.mark.unit
def test_compute_one_feed_falls_back_when_direction_ids_all_null(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import pandas as pd

    class _StatsFeed(_DirectionFeed):
        def __init__(self, direction_values: list[Any]) -> None:
            super().__init__(direction_values)
            self.routes = pd.DataFrame(
                {"route_id": ["r"], "route_type": [3], "agency_id": ["agency_1"]}
            )
            self.stop_times = pd.DataFrame(
                {
                    "trip_id": ["t0"],
                    "stop_id": ["S1"],
                    "stop_sequence": [1],
                    "arrival_time": ["08:00:00"],
                    "departure_time": ["08:00:00"],
                }
            )
            self.stops = pd.DataFrame(
                {"stop_id": ["S1"], "stop_lon": [12.5], "stop_lat": [45.0]}
            )
            self.split_args: list[bool] = []

        def compute_stop_stats(self, **kwargs: Any) -> Any:
            self.split_args.append(kwargs["split_directions"])
            return pd.DataFrame({"stop_id": ["S1"], "mean_headway": [10.0]})

    feed = _StatsFeed([None])
    _stub_gtfs_kit(monkeypatch, feed)
    _bare_zip(tmp_path / "feed_a.zip")  # opened before the stubbed read

    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(tmp_path / "feed_a.zip")],
        representative_date="20240117",
    )
    records = list(
        GtfsLoader()._compute_one_feed(
            feed_path=tmp_path / "feed_a.zip",
            params=params,
            region_polygon=sg.box(12.0, 44.5, 13.0, 45.5),
        )
    )

    assert feed.split_args == [False]
    assert records[0].split_directions is False


@pytest.mark.unit
def test_compute_one_feed_keeps_direction_split_when_direction_ids_exist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import pandas as pd

    class _StatsFeed(_DirectionFeed):
        def __init__(self) -> None:
            super().__init__(["0"])
            self.routes = pd.DataFrame(
                {"route_id": ["r"], "route_type": [3], "agency_id": ["agency_1"]}
            )
            self.stop_times = pd.DataFrame(
                {
                    "trip_id": ["t0"],
                    "stop_id": ["S1"],
                    "stop_sequence": [1],
                    "arrival_time": ["08:00:00"],
                    "departure_time": ["08:00:00"],
                }
            )
            self.stops = pd.DataFrame(
                {"stop_id": ["S1"], "stop_lon": [12.5], "stop_lat": [45.0]}
            )
            self.split_args: list[bool] = []

        def compute_stop_stats(self, **kwargs: Any) -> Any:
            self.split_args.append(kwargs["split_directions"])
            return pd.DataFrame(
                {"stop_id": ["S1"], "direction_id": ["0"], "mean_headway": [10.0]}
            )

    feed = _StatsFeed()
    _stub_gtfs_kit(monkeypatch, feed)
    _bare_zip(tmp_path / "feed_a.zip")  # opened before the stubbed read

    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(tmp_path / "feed_a.zip")],
        representative_date="20240117",
    )
    records = list(
        GtfsLoader()._compute_one_feed(
            feed_path=tmp_path / "feed_a.zip",
            params=params,
            region_polygon=sg.box(12.0, 44.5, 13.0, 45.5),
        )
    )

    assert feed.split_args == [True]
    assert records[0].split_directions is True


# ---------------------------------------------------------------------
# _interpolate_stop_times — index-alignment regression (Phase 2 / F8).
# ---------------------------------------------------------------------


class _FakeFeed:
    """Minimal gtfs-kit Feed stand-in exposing ``stop_times`` + ``copy``."""

    def __init__(self, stop_times: Any) -> None:
        self.stop_times = stop_times

    def copy(self) -> _FakeFeed:
        return _FakeFeed(self.stop_times.copy())


@pytest.mark.unit
def test_interpolate_stop_times_aligns_per_row() -> None:
    """Interleaved trips (file order != grouped order) used to scramble
    interpolated times: ``groupby(...).reset_index()`` produced a fresh
    order-shuffled index that pandas label-aligned against the original
    ``stop_times``. The fix keeps each row's identity, so each null fills
    from its OWN trip's neighbours."""
    import pandas as pd

    from ghsci.loaders.builtins.gtfs import _interpolate_stop_times

    # Trips A and B interleaved by row; the middle stop of each trip is
    # null and must interpolate to that trip's own midpoint.
    st = pd.DataFrame(
        {
            "trip_id": ["B", "A", "B", "A", "B", "A"],
            "stop_sequence": [1, 1, 2, 2, 3, 3],
            "arrival_time": [
                "08:00:00",
                "09:00:00",
                None,
                None,
                "08:10:00",
                "09:30:00",
            ],
            "departure_time": [
                "08:00:00",
                "09:00:00",
                None,
                None,
                "08:10:00",
                "09:30:00",
            ],
        }
    )
    new_feed, did_interpolate = _interpolate_stop_times(_FakeFeed(st))

    assert did_interpolate is True
    res = new_feed.stop_times.set_index(["trip_id", "stop_sequence"])
    # Each trip's middle stop fills from its OWN neighbours (equal-spaced
    # linear over 3 stops → midpoint), not the other trip's.
    assert res.loc[("B", 2), "arrival_time"] == "08:05:00"
    assert res.loc[("A", 2), "arrival_time"] == "09:15:00"
    assert res.loc[("B", 2), "departure_time"] == "08:05:00"
    assert res.loc[("A", 2), "departure_time"] == "09:15:00"
    # Non-null rows untouched.
    assert res.loc[("A", 1), "arrival_time"] == "09:00:00"
    assert res.loc[("B", 3), "arrival_time"] == "08:10:00"


# ---- F23: in-window trip counts use seconds, not string compare ----------


@pytest.mark.unit
def test_in_window_counts_handle_non_zero_padded_times() -> None:
    """A feed with a non-zero-padded departure ("9:30:00") must count in
    the AM-peak window [07:00:00, 10:00:00). String comparison ranked
    "9:30:00" > "10:00:00" and silently dropped it."""
    import pandas as pd

    from ghsci.loaders.builtins.gtfs import _compute_in_window_trip_counts

    class _WindowFeed:
        def __init__(self) -> None:
            self.trips = pd.DataFrame({"service_id": ["s1"], "trip_id": ["t1"]})
            self.stop_times = pd.DataFrame(
                {
                    "trip_id": ["t1", "t1"],
                    "stop_id": ["A", "B"],
                    "departure_time": ["9:30:00", "11:00:00"],  # B is out of window
                    "arrival_time": ["9:30:00", "11:00:00"],
                }
            )

        def get_active_services(self, date: str) -> list[str]:
            return ["s1"]

    counts = _compute_in_window_trip_counts(
        feed=_WindowFeed(),
        dates=["20240117"],
        time_start="07:00:00",
        time_end="10:00:00",
    )
    assert counts == {"A": 1}


def test_external_file_reports_one_per_feed() -> None:
    """Raw-zone inventory: one gtfs.zip report per configured feed."""
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    reports = GtfsLoader.external_file_reports(
        {"feed_paths": ["/feeds/a.zip", "/feeds/b.zip"]}
    )
    assert [str(r.path) for r in reports] == ["/feeds/a.zip", "/feeds/b.zip"]
    assert all(r.format == "gtfs.zip" for r in reports)
    assert GtfsLoader.external_file_reports({}) == []


@pytest.mark.unit
def test_derive_caches_stop_records_and_force_refresh_recomputes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Tier-2 stats cache: the expensive per-feed gtfs-kit compute runs once;
    a rebuild with unchanged inputs reuses the cached stop records. force_refresh
    recomputes."""
    computes = {"n": 0}

    def _fake_compute(
        self: GtfsLoader,
        *,
        feed_path: Path,
        params: GtfsLoaderParams,
        region_polygon: BaseGeometry,
    ) -> list[_StopRecord]:
        computes["n"] += 1
        return [
            _stop(feed_id=feed_path.stem, raw_id="S1", lon=12.5, lat=45.0, headway=5.0)
        ]

    monkeypatch.setattr(GtfsLoader, "_compute_one_feed", _fake_compute)

    aoi = sg.box(12.0, 44.5, 13.0, 45.5)
    region_upstream = _make_region_upstream(aoi)
    base_params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(tmp_path / "feed_a.zip")],
        representative_date="20240117",
    ).model_dump()

    def _derive(*, force: bool) -> Any:
        # Shared artifact_dir so the Tier-2 cache persists across the two runs.
        ctx = _make_ctx(params=base_params, tmp_path=tmp_path).model_copy(
            update={"artifact_dir": tmp_path / "artifacts", "force_refresh": force}
        )
        return GtfsLoader().derive(ctx, {"region": region_upstream})

    b1 = _derive(force=False)
    assert computes["n"] == 1
    assert len(b1.features) == 1
    # Rebuild, unchanged inputs → cache HIT, no recompute, same feature.
    b2 = _derive(force=False)
    assert computes["n"] == 1
    assert b2.features[0].attributes_json["headway_min"] == 5.0
    # force_refresh → recompute.
    _derive(force=True)
    assert computes["n"] == 2


@pytest.mark.unit
def test_direction_split_verdict_spans_every_analysis_date() -> None:
    """The verdict is taken once and handed to a 43-date `compute_stop_stats`. gtfs-kit
    raises `ValueError("At least one trip direction ID value must be non-NaN.")` for ANY
    single date whose active trips all have a blank direction_id — so probing only
    `representative_date` CRASHES THE WHOLE GTFS INGEST the first time a holiday
    timetable inside the range omits the field. Real feeds do that routinely.

    The bundled Las Palmas feed carries direction_id every day, so the shipped example
    hides this completely — which is exactly why it needs a test."""

    class _Feed:
        """Weekday service has direction_id; one holiday inside the range does not."""

        def __init__(self) -> None:
            self.trips = pd.DataFrame(
                {
                    "trip_id": ["t1", "t2", "h1"],
                    "service_id": ["wk", "wk", "hol"],
                    "direction_id": ["0", "1", None],
                }
            )

        def get_active_services(self, date: str) -> list[str]:
            return ["hol"] if date == "20240117" else ["wk"]

    feed = _Feed()
    week = ["20240115", "20240116", "20240117", "20240118", "20240119"]

    # Each day on its own: the holiday is unusable, every other day is fine.
    assert _feed_has_usable_direction_ids_across(feed, ["20240115"]) is True
    assert _feed_has_usable_direction_ids_across(feed, ["20240117"]) is False

    # The verdict handed to compute_stop_stats must therefore be False for the RANGE —
    # probing only the representative date would say True and gtfs-kit would raise on
    # the 17th, killing the whole ingest.
    assert _feed_has_usable_direction_ids_across(feed, week) is False
    assert _feed_has_usable_direction_ids_across(feed, ["20240115", "20240116"]) is True


@pytest.mark.unit
def test_dates_with_no_service_do_not_veto_the_direction_split() -> None:
    """A date with NO active service contributes nothing to the headway. Counting it as
    "no direction ids" would needlessly disable splitting for the whole feed."""

    class _Feed:
        def __init__(self) -> None:
            self.trips = pd.DataFrame(
                {"trip_id": ["t1"], "service_id": ["wk"], "direction_id": ["0"]}
            )

        def get_active_services(self, date: str) -> list[str]:
            return [] if date == "20240117" else ["wk"]  # the 17th is a service gap

    assert (
        _feed_has_usable_direction_ids_across(
            _Feed(), ["20240115", "20240117", "20240118"]
        )
        is True
    )


@pytest.mark.unit
def test_partially_blank_direction_id_disables_the_split_rather_than_losing_stops() -> (
    None
):
    """`direction_id` is an OPTIONAL GTFS field and partial population is routine (merged
    multi-operator feeds, loop routes). When splitting, gtfs-kit DISCARDS null-direction
    trips outright::

        f = f.loc[lambda x: x.direction_id.notnull()]   # gtfs_kit/stops.py

    So the old "ANY non-blank -> split" rule meant one route populating the field was
    enough to throw away every trip on the routes that did not — and the stops they serve
    lost their headway entirely (measured: they vanished from the output completely).

    Requiring the field on EVERY active trip costs the direction split for such a feed
    (headway is pooled instead of min-per-direction) — a METHODOLOGY change, not data
    loss. Losing a methodology beats losing stops."""

    class _Feed:
        def __init__(self, direction_ids: list[Any]) -> None:
            self.trips = pd.DataFrame(
                {
                    "trip_id": [f"t{i}" for i in range(len(direction_ids))],
                    "service_id": ["wk"] * len(direction_ids),
                    "direction_id": direction_ids,
                }
            )

        def get_active_services(self, date: str) -> list[str]:
            return ["wk"]

    # Every trip populated -> split is safe.
    assert (
        _feed_has_usable_direction_ids_across(_Feed(["0", "1", "0"]), ["20240117"])
        is True
    )
    # PARTIAL population -> must NOT split (gtfs-kit would discard the blank ones).
    assert (
        _feed_has_usable_direction_ids_across(_Feed(["0", None, "1"]), ["20240117"])
        is False
    )
    assert (
        _feed_has_usable_direction_ids_across(_Feed(["0", "", "1"]), ["20240117"])
        is False
    )
    # Entirely blank -> also no split (gtfs-kit raises).
    assert (
        _feed_has_usable_direction_ids_across(_Feed([None, None]), ["20240117"])
        is False
    )


@pytest.mark.unit
def test_compute_one_feed_refuses_a_zip_bomb_before_reading_it(tmp_path: Path) -> None:
    bomb = tmp_path / "bomb.zip"
    with ZipFile(bomb, "w", ZIP_DEFLATED) as zf:
        zf.writestr("stop_times.txt", b"0" * 4 * 2**20)
    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(bomb)],
        representative_date="20240117",
    )
    with pytest.raises(GtfsFeedRefused, match="expands"):
        list(
            GtfsLoader()._compute_one_feed(
                feed_path=bomb,
                params=params,
                region_polygon=sg.box(12.0, 44.5, 13.0, 45.5),
            )
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    "days",
    [
        {
            "representative_date": "20260915",
            "date_range": ("2026914", "20260921"),
        },  # 7 digits
        {
            "representative_date": "20260901",
            "date_range": ("20260914", "20260921"),
        },  # outside
        {
            "representative_date": "20260921",
            "date_range": ("20260914", "20260921"),
        },  # end is excluded
        {
            "representative_date": "20260105",
            "date_range": ("20260105", "20280105"),
        },  # two years
    ],
)
def test_days_that_cannot_be_meant_are_refused(days: dict[str, Any]) -> None:
    """Review item m: 8-digit dates, the representative date inside its range
    (end-exclusive), at most a year; the same for each feed's own days."""
    from ghsci.loaders.builtins._gtfs_days import FeedDates

    with pytest.raises(ValidationError):
        _params(**days)
    with pytest.raises(ValidationError):
        _params(
            representative_date="20260915",
            feed_dates={"x.zip": FeedDates.model_construct(**days)},
        )
