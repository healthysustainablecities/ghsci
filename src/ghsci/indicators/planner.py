"""Indicator planner — select the schedulable indicator set for a run.

Per ``10_INDICATOR_EXECUTION.md`` "Planner contract": pure, read-only metadata
work (no canonical I/O). An indicator is schedulable iff every declared input
(``FeatureInput`` / ``ObservationInput`` / ``IndicatorResultInput``) can be
satisfied by (a) a loader in this apply via its ``LoaderSpec.produces_*``, (b)
existing project state from prior applies, or (c) another schedulable indicator
(transitive, cycle-safe). Composite indicators are satisfiable only when their
full upstream chain bottoms out in loader-produced or already-present data.

This lives in the indicators subsystem (it serves the indicator catalog +
worker), not in the apply resolver; ``ghsci.orchestration.resolver`` re-exports
``resolve_indicator_run_args`` for back-compat.
"""

from __future__ import annotations

import graphlib
import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ghsci.indicators.registry import indicator_registry
from ghsci.storage.errors import UnresolvableConfigError

_log = logging.getLogger("ghsci.indicators.planner")


class IndicatorRunArgs(BaseModel):
    """Output of ``resolve_indicator_run_args`` (an ``indicator_computation`` run)."""

    model_config = ConfigDict(extra="forbid")

    indicator_slugs: list[str]
    """Schedulable slugs in topological order (composites after deps)."""
    network_mode: str
    """Travel-mode run dimension (= ``street_network.profile``)."""
    params_by_slug: dict[str, dict[str, Any]] = Field(default_factory=dict)
    """Per-indicator project parameters (the indicator analogue of
    ``params_by_role``): slug → params dict, threaded into the worker's
    ``parameters_json``. Populated from ``project_config.indicators.overrides``
    (validated + merged over each indicator's parameter-model defaults). Empty
    for indicators that take only spec defaults."""
    disabled_slugs: list[str] = Field(default_factory=list)
    """Validated ``indicators.disabled`` (sorted). Threaded into the
    orchestrator → resolver ``unavailable_upstreams`` invariant so a disabled
    producer's frozen prior result_set is never consumed by a scheduled
    consumer (optional inputs fall back to the absent container instead)."""


def catalog_execution_order() -> tuple[str, ...]:
    """Every registered indicator slug in execution (run) order.

    Topological over ``IndicatorResultInput`` edges — a producer sorts before the
    composites/rollups that consume it — via ``graphlib.TopologicalSorter``, which
    yields predecessors before dependents (consistent with ``loaders/dag.py``). This
    is the order the worker runs indicators in, and the order the UI displays them in.

    Deliberately NOT memoised: tests register indicators dynamically and the topo
    sort of the (small) catalog is sub-millisecond, so a cache would only risk
    silently dropping a late-registered slug.
    """
    from ghsci.indicators.idl import IndicatorResultInput

    specs_by_slug = {s.slug: s for s in indicator_registry.all_specs()}

    def _deps(slug: str) -> set[str]:
        # Only edges to registered indicators participate in the ordering; an input
        # pointing at an unregistered slug can never be schedulable anyway.
        return {
            inp.dependency_indicator_slug
            for inp in specs_by_slug[slug].inputs.values()
            if isinstance(inp, IndicatorResultInput)
            and inp.dependency_indicator_slug in specs_by_slug
        }

    sorter = graphlib.TopologicalSorter({slug: _deps(slug) for slug in specs_by_slug})
    try:
        return tuple(sorter.static_order())
    except graphlib.CycleError as exc:
        cycle = exc.args[1] if len(exc.args) > 1 else exc.args
        raise UnresolvableConfigError(
            f"indicator dependency cycle detected: {cycle}"
        ) from exc


def _resolve_schedulable_indicator_slugs(
    *,
    loader_classes: list[type],
    project_backend: Any,
    params_by_role: dict[str, dict[str, Any]] | None = None,
    network_mode: str | None = None,
    disabled_slugs: set[str] | None = None,
) -> list[str]:
    """Filter the registered indicator catalog to those whose declared inputs
    are satisfiable in this run (see module docstring).

    Returns slugs in topological order so the orchestrator can schedule
    composites strictly after their dependencies. Indicators whose inputs
    cannot be satisfied are omitted (not failed): scheduling an unrunnable
    indicator is a planner error to avoid, not a worker error to report.

    ``disabled_slugs`` (``indicators.disabled``) are treated as unschedulable
    *inside* the feasibility pass, so the cascade the config promises falls out
    of the existing clause-c logic: a composite whose required dependency is
    disabled (and has no other satisfaction path) drops out of the run instead
    of failing at compute — and a disabled producer's *prior* result_set is not
    a valid dependency target either (a composite must not keep consuming a
    frozen result the project explicitly turned off).
    """
    from ghsci.indicators.idl import (
        AssetInput,
        FeatureAttributeInput,
        FeatureInput,
        IndicatorResultInput,
        ObservationInput,
        ParameterInput,
    )

    # ---- 1. Gather producer/availability sets ---------------------

    produced_feature_types: set[str] = set()
    produced_observation_keys: set[str] = set()
    for cls in loader_classes:
        spec = getattr(cls, "__loader_spec__", None)
        if spec is None:
            continue
        produced_feature_types.update(spec.produces_feature_types)
        produced_observation_keys.update(spec.produces_observation_keys)
        # Per-instance ``attribute_key`` augments the static spec for
        # general-purpose loaders (e.g. RasterGridLoader, configurable for any
        # raster product). Without this, a pop-configured RasterGridLoader
        # writes ``population_total`` observations but the planner thinks no
        # loader produces them and silently schedules zero indicators (Codex
        # M10.6.4 round-2 finding #1).
        if params_by_role is not None:
            instance_params = params_by_role.get(spec.integration_role, {})
            instance_attr_key = instance_params.get("attribute_key")
            if isinstance(instance_attr_key, str):
                produced_observation_keys.add(instance_attr_key)

    # Per-input lookups against prior project state are issued lazily inside
    # the feasibility loop below — one short query per declared input via the
    # protocol's existing read methods.

    disabled = disabled_slugs or set()

    # ---- 2. Execution (topological) order over IndicatorResultInput edges -

    specs_by_slug = {s.slug: s for s in indicator_registry.all_specs()}
    ordered = list(catalog_execution_order())

    # ---- 3. Feasibility pass (in topo order) ----------------------

    schedulable: set[str] = set()

    # Prior-state feature probe, cached per type (many slugs share the same
    # feature inputs — network / sample_point / grid_cell). Probes actual
    # current features, NOT ``feature_type`` rows: apply provisioning upserts
    # every type row on each apply (including e.g. ``pt_stop`` in a no-GTFS
    # project), so type presence says nothing about data presence.
    _feature_presence: dict[str, bool] = {}

    def _features_present_in_prior_state(feature_type_slug: str) -> bool:
        cached = _feature_presence.get(feature_type_slug)
        if cached is not None:
            return cached
        try:
            present = bool(
                project_backend.feature.exists_current_feature_type(feature_type_slug)
            )
        except (AttributeError, NotImplementedError):
            present = False
        _feature_presence[feature_type_slug] = present
        return present

    def _feature_input_ok(inp: FeatureInput) -> bool:
        # An optional input (``required=False``) never blocks scheduling — its
        # feature type may legitimately be absent (e.g. a no-GTFS project has no
        # ``pt_stop`` features); the kernel handles the empty set.
        if not inp.required:
            return True
        return inp.feature_type_slug in produced_feature_types or (
            _features_present_in_prior_state(inp.feature_type_slug)
        )

    def _feature_attribute_input_ok(inp: FeatureAttributeInput) -> bool:
        """Feasible exactly when its feature type is.

        The attribute itself is not probed: an attribute like
        ``analysis_region_overlap_fraction`` is stamped on *every* cell the loader
        emits, so "grid_cell features exist" and "they carry the fraction" are the
        same fact. If they somehow are not, the aggregation's own guard raises with a
        precise message — far better than the planner silently dropping the indicator
        from the run and leaving the operator to wonder why the city has no
        population density."""
        if not inp.required:
            return True
        return inp.feature_type_slug in produced_feature_types or (
            _features_present_in_prior_state(inp.feature_type_slug)
        )

    def _observation_present_in_prior_state(
        attribute_key: str, feature_type_slug: str
    ) -> bool:
        """Probe whether ≥1 current observation exists for this
        (attribute_key, feature_type_slug). Treats repository errors as "not
        present" — better to under-schedule than crash the planner."""
        try:
            return bool(
                project_backend.observation.exists_current_observation(
                    attribute_key=attribute_key,
                    feature_type_slug=feature_type_slug,
                )
            )
        except (AttributeError, NotImplementedError):
            return False

    def _observation_input_ok(inp: ObservationInput) -> bool:
        if not inp.required:
            return True
        if inp.feature_type_slug is None:
            return False
        if inp.attribute_key in produced_observation_keys:
            # Loader-side declaration matches; assume it lands on the right
            # feature type (loader spec doesn't carry per-attribute pinning).
            return True
        return _observation_present_in_prior_state(
            inp.attribute_key, inp.feature_type_slug
        )

    def _upstream_result_present_in_prior_state(slug: str) -> bool:
        """Probe whether the upstream indicator has a current succeeded
        result_set in the project **for this run's travel mode** — matches the
        worker's own resolution path for ``IndicatorResultInput``."""
        try:
            rs = project_backend.indicator_result.find_current_succeeded_result_set(
                indicator_slug=slug,
                scenario_id=None,
                network_mode=network_mode,
            )
        except (AttributeError, NotImplementedError):
            return False
        return rs is not None

    def _result_input_ok(inp: IndicatorResultInput) -> bool:
        if not inp.required:
            return True
        # A disabled dependency is never a satisfaction path — not via this
        # run (it won't be scheduled) and not via a prior result_set (the
        # project turned the producer off; consuming its frozen output would
        # silently mix a live composite with dead upstream data).
        if inp.dependency_indicator_slug in disabled:
            return False
        # Either the upstream is scheduled to run in this apply (clause c —
        # transitive feasibility), OR a current succeeded result_set already
        # exists from a prior apply (clause b — prior project state).
        if inp.dependency_indicator_slug in schedulable:
            return True
        return _upstream_result_present_in_prior_state(inp.dependency_indicator_slug)

    for slug in ordered:
        if slug in disabled:
            continue
        spec = specs_by_slug[slug]
        ok = True
        for alias, inp in spec.inputs.items():
            if isinstance(inp, FeatureInput):
                ok = _feature_input_ok(inp)
            elif isinstance(inp, FeatureAttributeInput):
                ok = _feature_attribute_input_ok(inp)
            elif isinstance(inp, ObservationInput):
                ok = _observation_input_ok(inp)
            elif isinstance(inp, IndicatorResultInput):
                ok = _result_input_ok(inp)
            elif isinstance(inp, AssetInput | ParameterInput):
                # AssetInput / ParameterInput are not yet supported by the v1
                # worker; treat as not-satisfiable so we don't schedule
                # something the worker can't run. Warn so authoring one doesn't
                # silently vanish from every run (the planner drops it without
                # an error otherwise).
                _log.warning(
                    "indicator %r dropped from the run: input %r is a %s, which "
                    "the v1 worker does not support yet (AssetInput/ParameterInput "
                    "land in a later slice)",
                    slug,
                    alias,
                    type(inp).__name__,
                )
                ok = False
            if not ok:
                break
        if ok:
            schedulable.add(slug)

    # Return in topo order so composites schedule after deps.
    return [s for s in ordered if s in schedulable]


def resolve_indicator_run_args(
    project_config: Any,
    project_backend: Any,
) -> IndicatorRunArgs:
    """Resolve the schedulable indicator set for an ``indicator_computation`` run.

    Pure read-only planning against **prior project state**: with no loaders in
    the run, ``_resolve_schedulable_indicator_slugs`` probes the project's
    existing feature types, observations, and succeeded result_sets (clauses
    b/c of the planner contract) — exactly the state a previous ingest apply
    produced. Callers must have verified an ingest succeeded (else the result
    is ``[]``).
    """
    from ghsci.indicators.config import disabled_slugs, indicator_params_by_slug
    from ghsci.loaders.builtins.network_profiles import resolve_profile

    # Fail at submit, not 40 minutes into routing: the accessibility engine is
    # undirected, so a directed profile (cycling/driving) would have its
    # one-way semantics silently discarded. Ingest of such networks is legal;
    # computing indicators on them is not, until the directed engine lands.
    profile = project_config.street_network.profile
    if not resolve_profile(profile).bidirectional:
        raise ValueError(
            f"indicator run rejected: street_network.profile={profile!r} is a "
            "DIRECTED profile and the accessibility engine routes undirected — "
            "one-way restrictions would be silently ignored. Directed profiles "
            "are ingest-only until the directed routing engine lands; switch "
            "the project to a pedestrian profile for indicator computation."
        )

    disabled = disabled_slugs(project_config)
    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[],
        project_backend=project_backend,
        params_by_role=None,
        network_mode=project_config.street_network.profile,
        # ``indicators.disabled`` participates in feasibility (not a
        # post-filter) so disabling a producer cascades to its dependents.
        disabled_slugs=disabled,
    )
    # Per-indicator parameter overrides (the indicator analogue of the loaders'
    # ``params_by_role``): each ``indicators.overrides[slug]`` is validated
    # against that indicator's parameter schema and merged over the model
    # defaults. Slugs without an override run on spec defaults (absent → {}).
    params_by_slug = indicator_params_by_slug(project_config, slugs)
    return IndicatorRunArgs(
        indicator_slugs=slugs,
        network_mode=project_config.street_network.profile,
        params_by_slug=params_by_slug,
        disabled_slugs=sorted(disabled),
    )


__all__ = [
    "IndicatorRunArgs",
    "catalog_execution_order",
    "resolve_indicator_run_args",
]
