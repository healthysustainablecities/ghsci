"""The sweep's oracle.

We have no ground truth for unfamiliar cities — nobody knows what Monaco's
walkability index *should* be — so nothing here asserts an expected value.
Each check is instead a property that must hold whatever the right answer is:
declared ranges, idempotency, coordinate validity, code provenance.

Nothing here carries a hand-maintained baseline. Per-region minimum feature
counts were tried and removed: keeping a table of expected counts per city is
maintenance that has to be re-baselined whenever OpenStreetMap legitimately
changes, and it duplicates a signal the pipeline should raise itself — which it
now does, via the loader-side ``loader_empty_batch`` warning.

Every function is ``(CaseRecord) -> InvariantResult``, pure, and free of pytest
imports so they can be unit-tested and reused by the renderer. The only outside
reference is the indicator registry, which is an import rather than a request:
``valid_min``/``valid_max`` appear on no API response.
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, ConfigDict

from ghsci.indicators import indicator_registry
from tests.sweep.models import CaseRecord

#: Statuses that mean "this case's results are on disk and correct". A resumed
#: case reports ``nothing_to_do`` because its work happened in an earlier
#: invocation — that is a pass, not a skip.
OK_STATUSES = frozenset({"succeeded", "nothing_to_do"})

#: Grains whose values are cheap enough to bounds-check on every case.
#: ``sample_point`` grain can run to hundreds of thousands of rows per
#: indicator; ``region`` and ``grid_cell`` catch the same class of bug.
BOUNDS_CHECKED_GRAINS = frozenset({"region", "grid_cell"})

PHASE_CEILING_S = 45 * 60.0
CASE_CEILING_S = 90 * 60.0
"""Absolute "a tester would walk away" ceilings. NOT performance baselines:
the sweep exists to prove robustness across parametrizations, and cross-machine
timings are not comparable anyway. These fire only for a hang."""


class InvariantResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    ok: bool
    detail: str = ""


def _ok(name: str) -> InvariantResult:
    return InvariantResult(name=name, ok=True)


def _fail(name: str, detail: str) -> InvariantResult:
    return InvariantResult(name=name, ok=False, detail=detail)


def terminal_status_ok(record: CaseRecord) -> InvariantResult:
    name = "terminal_status_ok"
    if record.error:
        return _fail(name, f"driver error: {record.error}")
    if record.status not in OK_STATUSES:
        return _fail(name, f"status={record.status!r}")
    return _ok(name)


def all_required_tasks_succeeded(record: CaseRecord) -> InvariantResult:
    name = "all_required_tasks_succeeded"
    problems = [
        f"{phase.get('phase_key')}: {phase.get('tasks_succeeded')}/"
        f"{phase.get('tasks_total')} ({phase.get('status')})"
        for phase in record.phases
        if phase.get("status") != "succeeded"
        or phase.get("tasks_succeeded") != phase.get("tasks_total")
    ]
    return _fail(name, "; ".join(problems)) if problems else _ok(name)


def values_within_declared_bounds(record: CaseRecord) -> InvariantResult:
    """Every computed value inside its indicator's declared ``valid_min``/
    ``valid_max``.

    The product now flags these itself (out-of-range rows are persisted
    ``quality_flag='suspect'``), which makes this an INDEPENDENT cross-check
    rather than a duplicate: the values endpoint returns bare
    ``{feature_id: float | None}`` with no quality flag, so a suspect row is
    invisible over HTTP. Without this the sweep would never notice enforcement
    had regressed.
    """
    name = "values_within_declared_bounds"
    specs = {spec.slug: spec for spec in indicator_registry.all_specs()}
    problems: list[str] = []
    for summary in record.indicators:
        if summary.intermediate:
            # A compute intermediate kept no rows to read, by design. Its
            # values were still range-checked where they were produced (the
            # worker's persisted-row mapping runs either way, flagging
            # out-of-range as `suspect`); what is lost here is only this
            # sweep's independent second opinion, and only for grains this
            # check already skipped — BOUNDS_CHECKED_GRAINS never included
            # sample_point. Re-run with GHSCI_PERSIST_SAMPLE_GRAIN=1 to get it
            # back.
            continue
        if summary.error:
            # Values that could not be read are not values that passed. Without
            # this, a `/values` endpoint 409-ing past its retry budget leaves
            # `non_null == 0`, the bounds loop skips the slug, and the case goes
            # green having checked nothing.
            problems.append(f"{summary.slug}: {summary.error}")
            continue
        if summary.result_grain not in BOUNDS_CHECKED_GRAINS:
            continue
        spec = specs.get(summary.slug)
        if spec is None or summary.non_null == 0:
            continue
        if spec.valid_min is not None and summary.min_value is not None:
            if summary.min_value < spec.valid_min:
                problems.append(
                    f"{summary.slug} min={summary.min_value} < {spec.valid_min}"
                )
        if spec.valid_max is not None and summary.max_value is not None:
            if summary.max_value > spec.valid_max:
                problems.append(
                    f"{summary.slug} max={summary.max_value} > {spec.valid_max}"
                )
    return _fail(name, "; ".join(problems)) if problems else _ok(name)


def some_indicators_computed(record: CaseRecord) -> InvariantResult:
    """The run produced indicator results at all.

    Deliberately weak, and it used to be two stronger things that were both
    wrong. "Every catalog indicator computed" fails any region with no GTFS
    feed, because ``GtfsLoader`` is then not in the chain and all 12 PT
    indicators become unschedulable — a documented feasibility omission. Its
    replacement, a per-region ``min_indicators`` floor from each first green
    run, was removed for the same reason as the feature floors: a hand-kept
    table of expected counts is maintenance that buys a signal the pipeline
    should raise itself.

    What survives is the part that needs no baseline — a run that computed
    nothing at all, or reported no catalog, is broken however you count it.
    """
    name = "some_indicators_computed"
    if not record.indicators:
        return _fail(name, "no indicators reported")
    if not any(s.computed for s in record.indicators):
        return _fail(name, f"none of {len(record.indicators)} indicators computed")
    return _ok(name)


def results_match_running_code(record: CaseRecord) -> InvariantResult:
    """A resumed case must not validate results produced by different code.

    Phase freshness is derived from the CONFIG alone, so editing an indicator
    kernel or a loader leaves every phase ``current``. The next sweep answers
    ``nothing_to_do`` in milliseconds and reports green — over results the
    current code never produced. That is the one way this sweep could actively
    mislead, so it is checked rather than documented.

    Only fires on the resume path: a case that actually ran was, by definition,
    run by the code that is running.
    """
    name = "results_match_running_code"
    if record.status != "nothing_to_do":
        return _ok(name)
    running = record.server_code_version
    stored = record.results_code_version
    if not running or not stored or running == stored:
        return _ok(name)
    return _fail(
        name,
        f"results were snapshotted under {stored!r} but the server is running "
        f"{running!r}; re-run this case with --force",
    )


def idempotent_rerun_is_nothing_to_do(record: CaseRecord) -> InvariantResult:
    """An identical, unforced re-POST must find nothing to do.

    Proves freshness fingerprinting works, and it is the same request that lets
    an interrupted sweep skip completed cases in milliseconds.
    """
    name = "idempotent_rerun_is_nothing_to_do"
    if record.status not in OK_STATUSES:
        # The probe is not run on a failed case — a failed workflow published
        # nothing, so a re-POST would start real work rather than answer a
        # question. Asserting here anyway would turn one failure into two and
        # bury the real cause under a cascade.
        return _ok(name)
    if record.rerun_status != "nothing_to_do":
        return _fail(name, f"rerun_status={record.rerun_status!r}")
    return _ok(name)


def layers_render(record: CaseRecord) -> InvariantResult:
    """A layer that claims features must return them, at real coordinates.

    Two failure modes, one check. A layer reporting a non-zero count but empty
    GeoJSON is broken outright. A layer whose coordinates fall outside lon/lat
    range is the documented CRS trap: ``sample_point`` is stored in the
    network's metric CRS, so a reader assuming EPSG:4326 emits UTM metres, and
    the map tile silently 204s while every other check stays green. Since
    ``metric_crs`` defaults to null and each city picks its own UTM zone, this
    is exactly a robustness-across-regions failure.
    """
    name = "layers_render"
    problems: list[str] = []
    for layer in record.layers:
        if layer.error:
            problems.append(f"{layer.type_slug}: {layer.error}")
            continue
        if layer.count > 0 and not layer.geojson_features:
            problems.append(
                f"{layer.type_slug}: manifest claims {layer.count} features, "
                "geojson returned none"
            )
            continue
        if layer.lon_min is None or layer.lat_min is None:
            continue
        out_of_range = (
            not -180.0 <= layer.lon_min <= 180.0
            or not -180.0 <= (layer.lon_max or 0.0) <= 180.0
            or not -90.0 <= layer.lat_min <= 90.0
            or not -90.0 <= (layer.lat_max or 0.0) <= 90.0
        )
        if out_of_range:
            problems.append(
                f"{layer.type_slug}: coordinates outside lon/lat range "
                f"({layer.lon_min}..{layer.lon_max}, {layer.lat_min}..{layer.lat_max})"
                " — likely served in the layer's metric CRS without transform"
            )
    return _fail(name, "; ".join(problems)) if problems else _ok(name)


def failures_carry_a_usable_incident(record: CaseRecord) -> InvariantResult:
    """A failed case must say something a non-developer can act on.

    Vacuously true for a green case. The beta audience will not read a stack
    trace, and a failure they cannot describe is a tester lost for good.
    """
    name = "failures_carry_a_usable_incident"
    if record.status in OK_STATUSES and not record.error:
        return _ok(name)
    if not record.diagnostics:
        return _fail(name, "case failed and produced no diagnostics")
    problems = []
    for detail in record.diagnostics:
        root = detail.get("root_incident") or {}
        if not root:
            problems.append(f"{detail.get('phase_key')}: no root incident")
        elif not str(root.get("user_message") or "").strip():
            problems.append(f"{detail.get('phase_key')}: incident has no user_message")
        elif not str(root.get("error_code") or "").strip():
            problems.append(f"{detail.get('phase_key')}: incident has no error_code")
    return _fail(name, "; ".join(problems)) if problems else _ok(name)


def duration_within_ceiling(record: CaseRecord) -> InvariantResult:
    """Hang detection, not a performance gate."""
    name = "duration_within_ceiling"
    problems: list[str] = []
    if record.duration_s > CASE_CEILING_S:
        problems.append(f"case took {record.duration_s}s > {CASE_CEILING_S}s")
    starts = {
        obs.key: obs.at_s
        for obs in record.observations
        if obs.kind == "phase" and obs.status == "running"
    }
    for obs in record.observations:
        if obs.kind != "phase" or obs.key not in starts:
            continue
        if obs.status in ("succeeded", "failed"):
            elapsed = obs.at_s - starts[obs.key]
            if elapsed > PHASE_CEILING_S:
                problems.append(f"phase {obs.key} took {elapsed:.0f}s")
    return _fail(name, "; ".join(problems)) if problems else _ok(name)


#: Checks needing only the record.
CASE_INVARIANTS: tuple[Callable[[CaseRecord], InvariantResult], ...] = (
    terminal_status_ok,
    all_required_tasks_succeeded,
    some_indicators_computed,
    values_within_declared_bounds,
    idempotent_rerun_is_nothing_to_do,
    results_match_running_code,
    layers_render,
    failures_carry_a_usable_incident,
    duration_within_ceiling,
)


def evaluate(record: CaseRecord) -> list[InvariantResult]:
    """Every invariant against one case, in a stable order.

    Takes only the record: no invariant needs the corpus entry any more, now
    that the per-region floors are gone in favour of the loader-side
    empty-batch warning.
    """
    return [check(record) for check in CASE_INVARIANTS]
