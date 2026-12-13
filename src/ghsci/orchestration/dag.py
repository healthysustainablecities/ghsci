"""DAG construction for an apply run.

Per ``12_ORCHESTRATION.md`` "DAG construction (at apply time)". The
plan is a typed Pydantic model so the orchestrator and tests can
inspect / persist it without touching live database state. The
orchestrator (``orchestrator.py``) consumes the plan to write
``tasks`` rows and to drive sequential dispatch.

Slice-1 simplification: the plan represents one ``loader_step`` task
per loader (collapsing each loader's declared ``transformation_steps``
into a single task because the runtime tracks them as one
``ingestion_run`` row). The architecture's "one task per
transformation_step" expansion lands when the runtime adds per-step
lifecycle (separate slice) — the persisted DAG shape stays
compatible because the task ``node_ref`` already encodes
``<provider>.<integration_role>.<step-or-collapsed>``.

The one step already split out is a source download: a loader that fetches its
source from an online service gets a ``<provider>.<integration_role>.download``
task of its own, which the loader's task depends on. Downloads start as soon as
their upstreams exist, all at once, so the user sees each one as a step rather
than inside whichever loader happens to be waiting for it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict

from ghsci.indicators import indicator_registry
from ghsci.loaders import loader_registry
from ghsci.loaders.dag import topological_order
from ghsci.loaders.registry import LoaderRegistry
from ghsci.storage.ids import RunId, TaskId
from ghsci.storage.interfaces.task import TaskKind, TaskWrite


def result_dependency_slugs(slug: str) -> set[str]:
    """Slugs this indicator reads via ``IndicatorResultInput`` (required AND
    optional) — the producer→composite dependency edges. Persisted on the task
    rows here and used by the orchestrator's skip cascade at dispatch. Optional
    deps are included deliberately: a *scheduled-and-failed* optional producer
    is an incident (skip the consumer, don't mix epochs), while a *not-scheduled*
    one produces no edge/no skip because callers intersect with the run's
    contents — preserving the absent-fallback path (e.g. no-GTFS pt_any)."""
    from ghsci.indicators.idl import IndicatorResultInput

    return {
        inp.dependency_indicator_slug
        for inp in indicator_registry.get_spec(slug).inputs.values()
        if isinstance(inp, IndicatorResultInput)
    }


class ApplyDagPlan(BaseModel):
    """Pre-persistence view of the run's task DAG.

    Each entry corresponds 1:1 to a ``TaskWrite`` ready for
    ``TaskProgressWriter.bulk_insert_tasks``. ``loader_classes`` and
    ``indicator_slugs`` preserve dispatch order (already topologically
    ordered) so the orchestrator can iterate without re-walking the
    graph.
    """

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    tasks: list[TaskWrite]
    loader_classes: list[type]
    """Topologically ordered loader classes; pairs with the
    ``loader_step`` entries in ``tasks`` (in the same order)."""
    indicator_slugs: list[str]
    """Indicator slugs to compute after the loader chain."""
    loader_task_ids: list[TaskId]
    """One id per loader, in the same order as ``loader_classes``."""
    indicator_task_ids: list[TaskId]
    """One id per indicator, in the same order as ``indicator_slugs``."""
    download_task_ids: dict[str, TaskId] = {}
    """The download task of each loader that fetches its source, by
    integration role."""


def build_apply_dag(
    *,
    run_id: RunId,
    loader_classes: list[type],
    indicator_slugs: list[str],
    registry: LoaderRegistry | None = None,
    downloads_source: Callable[[type], bool] = lambda _cls: False,
) -> ApplyDagPlan:
    """Build the task DAG for an apply run.

    ``loader_classes`` may name only the leaf loaders (e.g.
    ``[RasterGridLoader]``); ``topological_order`` walks ``upstream_loaders``
    against ``registry`` to expand the closure (optional upstreams are
    followed only when selected). Pass the global
    ``loader_registry`` (default) to resolve those upstreams.

    Edges:
    - Each loader_step depends on the preceding loader_step in
      topological order. (This is conservative; the architecture's
      stricter edges based on ``upstream_loaders`` are equivalent
      for v1's linear chain region → grid → ghs_pop.)
    - A loader for which ``downloads_source`` holds also depends on its
      download task, which depends only on that loader's own upstreams.
    - Each indicator_compute depends on every loader_step (conservative),
      plus the task of every ``IndicatorResultInput`` dependency (required
      and optional) scheduled in the same run (the producer→composite edges
      the orchestrator's skip cascade enforces at dispatch).
    """
    ordered = topological_order(loader_classes, registry=registry or loader_registry)

    loader_node_refs: list[str] = []
    for cls in ordered:
        spec: Any = cls.__loader_spec__  # type: ignore[attr-defined]
        loader_node_refs.append(
            f"{spec.provider}.{spec.integration_role}."
            + "|".join(spec.transformation_steps)
        )
    # Stable within a phase run: recovery replans onto the same durable task
    # identities instead of creating a parallel DAG after every restart.
    loader_task_ids = [
        TaskId(uuid5(NAMESPACE_URL, f"ghsci:{run_id}:loader:{node_ref}"))
        for node_ref in loader_node_refs
    ]
    indicator_task_ids = [
        TaskId(uuid5(NAMESPACE_URL, f"ghsci:{run_id}:indicator:{slug}"))
        for slug in indicator_slugs
    ]

    tid_by_role = {
        cls.__loader_spec__.integration_role: tid  # type: ignore[attr-defined]
        for cls, tid in zip(ordered, loader_task_ids, strict=True)
    }
    download_task_ids: dict[str, TaskId] = {}

    tasks: list[TaskWrite] = []

    for idx, (cls, tid, node_ref) in enumerate(
        zip(ordered, loader_task_ids, loader_node_refs, strict=True)
    ):
        depends = [loader_task_ids[idx - 1]] if idx > 0 else []
        if downloads_source(cls):
            spec = cls.__loader_spec__  # type: ignore[attr-defined]
            download_ref = f"{spec.provider}.{spec.integration_role}.download"
            download_tid = TaskId(
                uuid5(NAMESPACE_URL, f"ghsci:{run_id}:loader:{download_ref}")
            )
            download_task_ids[spec.integration_role] = download_tid
            tasks.append(
                TaskWrite(
                    id=download_tid,
                    run_id=run_id,
                    kind=_LOADER,
                    node_ref=download_ref,
                    # Required upstreams only: an optional one that fails
                    # must not leave this required row "skipped".
                    depends_on_task_ids=[
                        tid_by_role[role]
                        for role in spec.upstream_loaders
                        if role in tid_by_role
                    ],
                    # The loader cannot run without its source.
                    required=True,
                )
            )
            depends.append(download_tid)
        tasks.append(
            TaskWrite(
                id=tid,
                run_id=run_id,
                kind=_LOADER,
                node_ref=node_ref,
                depends_on_task_ids=depends,
                # A failed loader invalidates everything downstream, unless it
                # says it is optional (ADR D6).
                required=cls.__loader_spec__.required,  # type: ignore[attr-defined]
            )
        )

    # Producer→composite edges: an indicator additionally depends on the task
    # of every IndicatorResultInput dependency scheduled in this run
    # (indicator_slugs is topologically ordered, so the producer's tid exists
    # by the time its consumer is built).
    tid_by_slug = dict(zip(indicator_slugs, indicator_task_ids, strict=True))
    for slug, tid in zip(indicator_slugs, indicator_task_ids, strict=True):
        dep_tids = [
            tid_by_slug[dep]
            for dep in sorted(result_dependency_slugs(slug))
            if dep in tid_by_slug
        ]
        tasks.append(
            TaskWrite(
                id=tid,
                run_id=run_id,
                kind=_INDICATOR,
                node_ref=slug,
                depends_on_task_ids=list(loader_task_ids) + dep_tids,
                # One broken indicator must not brick the phase: failures
                # surface as warnings on a succeeded phase (ADR D6). Flips to
                # per-indicator judgement when the is_critical slice lands.
                required=False,
            )
        )

    return ApplyDagPlan(
        tasks=tasks,
        loader_classes=ordered,
        indicator_slugs=list(indicator_slugs),
        loader_task_ids=loader_task_ids,
        indicator_task_ids=indicator_task_ids,
        download_task_ids=download_task_ids,
    )


_LOADER: TaskKind = "loader_step"
_INDICATOR: TaskKind = "indicator_compute"
