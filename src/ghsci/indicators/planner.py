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
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ghsci.indicators.registry import indicator_registry
from ghsci.storage.errors import UnresolvableConfigError


class IndicatorRunArgs(BaseModel):
    """Output of ``resolve_indicator_run_args`` (an ``indicator_only`` run)."""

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


def _resolve_schedulable_indicator_slugs(
    *,
    loader_classes: list[type],
    project_backend: Any,
    params_by_role: dict[str, dict[str, Any]] | None = None,
    network_mode: str | None = None,
) -> list[str]:
    """Filter the registered indicator catalog to those whose declared inputs
    are satisfiable in this run (see module docstring).

    Returns slugs in topological order so the orchestrator can schedule
    composites strictly after their dependencies. Indicators whose inputs
    cannot be satisfied are omitted (not failed): scheduling an unrunnable
    indicator is a planner error to avoid, not a worker error to report.
    """
    from ghsci.indicators.idl import (
        AssetInput,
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

    # Project state from prior applies. Reads are best-effort — missing
    # list/list_attribute_keys methods are treated as "nothing prior".
    available_feature_types: set[str] = set()
    try:
        for ft in project_backend.feature_type.list():
            available_feature_types.add(ft.type_slug)
    except (AttributeError, NotImplementedError):
        pass

    # Per-ObservationInput / per-IndicatorResultInput lookups against prior
    # project state are issued lazily inside the feasibility loop below — one
    # short query per declared input via the protocol's existing read methods.

    # ---- 2. Topo-sort indicator specs by IndicatorResultInput edges -

    specs_by_slug = {s.slug: s for s in indicator_registry.all_specs()}

    def _deps(slug: str) -> set[str]:
        spec = specs_by_slug[slug]
        # Only edges to registered indicators participate in the ordering; an
        # input pointing at an unregistered slug fails the feasibility pass
        # below (it can never be ``schedulable``).
        return {
            inp.dependency_indicator_slug
            for inp in spec.inputs.values()
            if isinstance(inp, IndicatorResultInput)
            and inp.dependency_indicator_slug in specs_by_slug
        }

    # ``graphlib.TopologicalSorter({node: predecessors})`` yields nodes with
    # predecessors before dependents — i.e. deps before the indicators that
    # consume them — and raises ``CycleError`` on a dependency cycle (sync-time
    # validation should already reject those; defend in depth). Consistent with
    # ``loaders/dag.py``, which also uses stdlib ``graphlib``.
    sorter = graphlib.TopologicalSorter({slug: _deps(slug) for slug in specs_by_slug})
    try:
        ordered: list[str] = list(sorter.static_order())
    except graphlib.CycleError as exc:
        cycle = exc.args[1] if len(exc.args) > 1 else exc.args
        raise UnresolvableConfigError(
            f"indicator dependency cycle detected: {cycle}"
        ) from exc

    # ---- 3. Feasibility pass (in topo order) ----------------------

    schedulable: set[str] = set()

    def _feature_input_ok(inp: FeatureInput) -> bool:
        # An optional input (``required=False``) never blocks scheduling — its
        # feature type may legitimately be absent (e.g. a no-GTFS project has no
        # ``pt_stop`` features); the kernel handles the empty set.
        if not inp.required:
            return True
        return (
            inp.feature_type_slug in produced_feature_types
            or inp.feature_type_slug in available_feature_types
        )

    def _observation_present_in_prior_state(
        attribute_key: str, feature_type_slug: str
    ) -> bool:
        """Probe whether ≥1 current observation exists for this
        (attribute_key, feature_type_slug). Treats repository errors as "not
        present" — better to under-schedule than crash the planner."""
        try:
            rows = project_backend.observation.list_current_observations(
                attribute_key=attribute_key,
                feature_type_slug=feature_type_slug,
                scenario_id=None,
                # Presence probe only — fetch one row, not the whole table.
                limit=1,
            )
        except (AttributeError, NotImplementedError):
            return False
        return bool(rows)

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
        # Either the upstream is scheduled to run in this apply (clause c —
        # transitive feasibility), OR a current succeeded result_set already
        # exists from a prior apply (clause b — prior project state).
        if inp.dependency_indicator_slug in schedulable:
            return True
        return _upstream_result_present_in_prior_state(inp.dependency_indicator_slug)

    for slug in ordered:
        spec = specs_by_slug[slug]
        ok = True
        for inp in spec.inputs.values():
            if isinstance(inp, FeatureInput):
                ok = _feature_input_ok(inp)
            elif isinstance(inp, ObservationInput):
                ok = _observation_input_ok(inp)
            elif isinstance(inp, IndicatorResultInput):
                ok = _result_input_ok(inp)
            elif isinstance(inp, AssetInput | ParameterInput):
                # AssetInput / ParameterInput are not yet supported by the v1
                # worker; treat as not-satisfiable so we don't schedule
                # something the worker can't run.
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
    """Resolve the schedulable indicator set for an ``indicator_only`` run.

    Pure read-only planning against **prior project state**: with no loaders in
    the run, ``_resolve_schedulable_indicator_slugs`` probes the project's
    existing feature types, observations, and succeeded result_sets (clauses
    b/c of the planner contract) — exactly the state a previous ingest apply
    produced. Callers must have verified an ingest succeeded (else the result
    is ``[]``).
    """
    from ghsci.indicators.config import filter_disabled, indicator_params_by_slug

    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=[],
        project_backend=project_backend,
        params_by_role=None,
        network_mode=project_config.street_network.profile,
    )
    # Drop slugs the project turned off via ``indicators.disabled``.
    slugs = filter_disabled(slugs, project_config)
    # Per-indicator parameter overrides (the indicator analogue of the loaders'
    # ``params_by_role``): each ``indicators.overrides[slug]`` is validated
    # against that indicator's parameter schema and merged over the model
    # defaults. Slugs without an override run on spec defaults (absent → {}).
    params_by_slug = indicator_params_by_slug(project_config, slugs)
    return IndicatorRunArgs(
        indicator_slugs=slugs,
        network_mode=project_config.street_network.profile,
        params_by_slug=params_by_slug,
    )


def resolve_analysis_indicator_run_args(
    project_config: Any,
    project_backend: Any,
    *,
    loader_classes: list[type],
    params_by_role: dict[str, dict[str, Any]] | None,
) -> IndicatorRunArgs:
    """Resolve indicators for a combined analysis run.

    Unlike ``resolve_indicator_run_args``, this planner can satisfy indicator
    inputs from loaders scheduled earlier in the same run. That is the key
    architectural behavior behind the user-facing "Update analysis" action:
    stale/missing map layers are rebuilt first, then indicators compute without
    making the user manually run two workflows.
    """
    from ghsci.indicators.config import filter_disabled, indicator_params_by_slug

    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=loader_classes,
        project_backend=project_backend,
        params_by_role=params_by_role,
        network_mode=project_config.street_network.profile,
    )
    slugs = filter_disabled(slugs, project_config)
    params_by_slug = indicator_params_by_slug(project_config, slugs)
    return IndicatorRunArgs(
        indicator_slugs=slugs,
        network_mode=project_config.street_network.profile,
        params_by_slug=params_by_slug,
    )


__all__ = [
    "IndicatorRunArgs",
    "resolve_indicator_run_args",
]
