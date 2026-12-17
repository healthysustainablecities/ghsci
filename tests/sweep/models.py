"""Typed shapes for the release sweep: corpus entries and case records.

The YAML schema and the JSONL schema are the same models. Validation is then
free, the driver cannot silently write a malformed record, and the renderer
reads typed objects instead of ``.get()``-ing a dict it hopes is shaped right.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Tier = Literal["A", "B", "C"]


class RegionExpectations(BaseModel):
    """What is known about a region, as a recorded fact rather than a threshold.

    An earlier version carried per-region minimum feature counts
    (``min_poi``, ``min_grid_cells``, …) set from each region's first green run.
    They were removed deliberately. Detecting "this loader read nothing" belongs
    in the loader, not in a hand-maintained table of numbers that has to be
    re-baselined every time OpenStreetMap legitimately changes — and the product
    already does it: ``LoaderRunner._evaluate_expectations`` emits a
    ``loader_empty_batch`` WARNING for every loader whose batch comes back
    empty, regardless of its declared minimums.
    """

    model_config = ConfigDict(extra="forbid")

    gtfs: bool = False
    """Whether a verified GTFS feed is pinned for this region. ``False`` means
    the ``gtfs`` variant is skipped — a recorded corpus fact, not a failure, so
    that "no PT indicators here" never reads as breakage."""


class CorpusRegion(BaseModel):
    """One region in the sweep corpus.

    ``osm_type``/``osm_id`` are the pin. Apply REFUSES an unpinned ``place``
    region (``source_canonicalization.py`` raises ``UnresolvableConfigError``),
    and pinning is also what keeps the sweep from hammering Nominatim, which is
    rate-limited to one call per second. They start ``None`` and are only ever
    written by ``scripts/pin_corpus.py``.
    """

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1)
    """Stable identifier. Half of the case key, and therefore an input to the
    project's deterministic uuid5 — renaming it orphans prior runs."""

    query: str = Field(min_length=1)
    country_code: str = Field(min_length=2, max_length=2)
    tier: Tier = "B"
    osm_type: str | None = None
    osm_id: int | None = None

    osm_extract_source: str | None = None
    """Which extract provider resolves this region's PBF, when the sweep-wide
    default ("Geofabrik") cannot serve it.

    Geofabrik publishes country files, so a region whose BUFFERED area of
    interest crosses a national border has nothing between the country file
    (rejected — it does not cover the buffer) and the continent. Andorra la
    Vella is the shape: Geofabrik offers Andorra at 781 km² and then `europe`
    at 28,669,488 km². Other providers publish grid tiles, and the same AOI
    resolves to a 9,075 km² tile under "any"."""

    expect: RegionExpectations = RegionExpectations()

    @property
    def is_pinned(self) -> bool:
        return self.osm_type is not None and self.osm_id is not None


class StatusObservation(BaseModel):
    """When a phase or task was first seen in a given status.

    Derived from the poll loop, not from the API: the workflow endpoints expose
    no timestamps at all, and there is no SSE route. At a 2 s poll on a
    15-minute phase the error is under a quarter of a percent — far below
    run-to-run variance, and it needs no new API surface.
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["phase", "task"]
    key: str
    status: str
    at_s: float
    """Seconds since the case started polling."""


class KnownIssue(BaseModel):
    """A waiver: one invariant, on one case, accepted until a date.

    This file is what keeps a weekly job alive past week three. Across nine
    unfamiliar cities some failures are real but not ours — an upstream feed
    withdrawn, a boundary retagged in OSM, a provider outage. Without somewhere
    to record "yes, known, here is why and who owns it", every run becomes a
    fresh archaeology session and the sweep gets ignored.

    The expiry is the part that matters. A waiver with no end date is how a
    known issue becomes permanent silence, so an expired entry FAILS the sweep
    and demands a decision: fix it, or consciously extend it.
    """

    model_config = ConfigDict(extra="forbid")

    region_key: str = "*"
    variant: str = "*"
    invariant: str = "*"
    """``*`` matches anything, so a whole region can be waived during an
    upstream outage without listing every check it breaks."""

    reason: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    """A person, not a team. An unowned waiver is never revisited."""

    expires_on: date

    def matches(self, region_key: str, variant: str, invariant: str) -> bool:
        return (
            self.region_key in ("*", region_key)
            and self.variant in ("*", variant)
            and self.invariant in ("*", invariant)
        )

    def is_expired(self, today: date) -> bool:
        return today > self.expires_on


class IndicatorSummary(BaseModel):
    """One indicator's results, REDUCED at collection time.

    The driver stores min/max rather than the full ``{feature_id: value}``
    payload: a bounds check needs only the extremes, and 43 indicators × 40
    cases of full payloads would make the artifact unreadable and enormous for
    no extra signal.
    """

    model_config = ConfigDict(extra="forbid")

    slug: str
    result_grain: str
    computed: bool
    result_set_id: str | None = None
    count: int = 0
    non_null: int = 0
    min_value: float | None = None
    max_value: float | None = None
    values_sha256: str | None = None
    """SHA-256 over the canonical ``(feature_ref, value)`` items, computed at
    collection time from the payload the driver already fetched. min/max prove
    bounds; this proves BIT-IDENTITY — it is what lets an archived sweep serve
    as the frozen methodology baseline (``tests.sweep.baseline_diff``) without
    storing four orders of magnitude more artifact."""
    intermediate: bool = False
    """This indicator computed, and deliberately kept no rows to read.

    Sample-grain results are compute intermediates (``indicators/_ephemeral``):
    consumed in memory by the grid rollup that follows them, never persisted, so
    ``/values`` 404s by design. Recorded as its own fact rather than folded into
    ``error``, because "the endpoint refused, as designed" and "the endpoint
    failed" are the same 404 to the driver and opposite facts to a reader — and
    an invariant that treats the first as a failure would go red on every case
    forever. Their values are in the generation snapshot's
    ``sample_point_results.parquet``, which is where bit-identity across the
    intermediate chain is checked (``tests/e2e/test_reference_project_layout_parity``)."""
    error: str | None = None


class LayerSummary(BaseModel):
    """One map layer: how many features it claims, and where they actually are.

    ``lon_min``..``lat_max`` is the bounding box of the returned GeoJSON. It
    exists to catch the CRS trap documented in CLAUDE.md: ``sample_point`` is
    stored in the network's metric CRS, not EPSG:4326, so a reader that assumes
    4326 emits UTM metres into a GeoJSON that claims to be lon/lat. Coordinates
    like (700000, 4800000) are the tell, and the corresponding map tile silently
    204s — features exist, nothing renders, every other invariant stays green.
    """

    model_config = ConfigDict(extra="forbid")

    type_slug: str
    count: int = 0
    """Feature count as reported by the layers manifest."""

    geojson_features: int | None = None
    lon_min: float | None = None
    lon_max: float | None = None
    lat_min: float | None = None
    lat_max: float | None = None
    error: str | None = None


class CaseRecord(BaseModel):
    """Everything one (region, variant) run produced. One JSONL line."""

    model_config = ConfigDict(extra="forbid")

    case_key: str
    region_key: str
    variant: str
    methodology: str | None = None
    """Which science methodology this arm ran under, when overridden.

    ``None`` means the config default. Recorded because two arms of a
    methodology comparison share a case key and a project by design — without
    this the artifacts are indistinguishable."""
    grid_size_m: float | None = None
    """Analysis cell size when overridden, for the same reason as
    ``methodology``: the resolution arms differ ONLY in this, so without it two
    artifacts of a resolution comparison cannot be told apart and the report
    cannot caption what it is comparing."""
    project_id: str
    started_at: str
    duration_s: float = 0.0
    workflow_run_id: str | None = None
    status: str | None = None
    """Terminal workflow status, or ``None`` when the case never got that far."""

    phases: list[dict[str, Any]] = []
    observations: list[StatusObservation] = []
    rerun_status: str | None = None
    """Status of the second, identical POST. ``nothing_to_do`` is the pass
    condition — it proves freshness fingerprinting works, and it is also what
    makes a re-invoked sweep skip completed cases in about a second."""

    indicators: list[IndicatorSummary] = []
    layers: list[LayerSummary] = []

    diagnostics: list[dict[str, Any]] = []
    """``RunDiagnosticsResponse`` per failed phase, collected only when the case
    did not succeed. The audience for this beta is non-developers, so "did the
    failure come with something a human could act on" is itself under test."""

    server_code_version: str | None = None
    """``code_version`` of the API that ran this case, from ``GET /health``."""

    results_code_version: str | None = None
    """``code_version`` stamped on the project's config snapshot.

    Present to catch a specific trap. Phase freshness is derived from the
    CONFIG only, so changing indicator or loader code leaves every phase
    ``current`` — a re-run then answers ``nothing_to_do`` and the sweep happily
    validates results computed by code that no longer exists. Comparing these
    two is what makes that visible; ``--force`` is the fix."""

    error: str | None = None
    """Set when the driver itself failed (transport, timeout, bad config) as
    opposed to the workflow failing, which shows up in ``status``."""
