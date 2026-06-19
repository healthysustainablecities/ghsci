"""In-process orchestrator (M6).

Per ``docs/architecture/12_ORCHESTRATION.md``: the orchestrator
materializes a typed run + task DAG in the global DB, then dispatches
each task through the existing ``LoaderRunner`` / ``IndicatorWorker``
runtime.

Slice 1 ships the **sequential single-process** dispatch path:
loaders run in topological order on the calling thread, indicators
run after all loaders complete. Cross-cutting concerns (SSE,
cancellation, OpenLineage, the asyncio + ProcessPoolExecutor pools,
the duplicate-run guard at task dispatch for resume-after-failure)
land in subsequent slices.
"""

from ghsci.orchestration.dag import ApplyDagPlan, build_apply_dag
from ghsci.orchestration.events import (
    OrchestrationEventBus,
    RunStatusEvent,
    TaskStatusEvent,
)
from ghsci.orchestration.lineage import (
    FileLineageEmitter,
    InMemoryLineageEmitter,
    LineageEmitter,
    NullLineageEmitter,
    OpenLineageEvent,
    build_lineage_emitter,
)
from ghsci.orchestration.orchestrator import Orchestrator
from ghsci.orchestration.resolver import (
    ResolvedApplyArgs,
    StaticApplyConfigResult,
    UnresolvableConfigError,
    resolve_apply_args,
    validate_static_apply_config,
)

__all__ = [
    "ApplyDagPlan",
    "FileLineageEmitter",
    "InMemoryLineageEmitter",
    "LineageEmitter",
    "NullLineageEmitter",
    "OpenLineageEvent",
    "Orchestrator",
    "OrchestrationEventBus",
    "ResolvedApplyArgs",
    "RunStatusEvent",
    "StaticApplyConfigResult",
    "TaskStatusEvent",
    "UnresolvableConfigError",
    "build_apply_dag",
    "build_lineage_emitter",
    "resolve_apply_args",
    "validate_static_apply_config",
]
