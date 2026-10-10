"""OpenLineage emission for the orchestrator.

Per ``12_ORCHESTRATION.md`` "OpenLineage at the run level":

- Run-level events fire by default (START on ``prepare``,
  COMPLETE/FAIL/ABORT on terminal). Per-task emission is a reserved
  v1.x slice, not a current switch.

Events are the **official** ``openlineage-python`` model (``RunEvent`` / ``Run`` /
``Job`` / ``RunState``) and are serialized by the official ``Serde`` — so the
emitted JSON tracks the OpenLineage spec without us hand-pinning ``schemaURL`` or
facet shapes (the prior hand-rolled Pydantic ``OpenLineageEvent`` was a standing
spec-drift risk). Architecture-specific run facets ride as plain custom facets,
which the classic ``Run.facets`` dict accepts directly:

- ``parent`` linking the orchestrator run to the originating request's W3C
  ``traceparent``;
- ``ghsci_apply`` carrying project_id, config_snapshot_id, scenario_id for
  downstream catalog lookups.

Transport is pluggable via the ``LineageEmitter`` Protocol — production writes one
JSONL file per run under ``DeploymentConfig.lineage.file_path``; the test fixture
uses ``InMemoryLineageEmitter`` for inspectable assertions. An HTTP transport
(POST to a Marquez/etc. endpoint) is now a thin wrapper over the official
``OpenLineageClient`` + ``HttpTransport`` — reserved as a v1.x slice.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from openlineage.client.run import Job, Run, RunEvent, RunState
from openlineage.client.serde import Serde

from ghsci.storage.ids import (
    ConfigSnapshotId,
    ProjectId,
    RunId,
    ScenarioId,
)
from ghsci.storage.interfaces.run import RunStatus

if TYPE_CHECKING:
    from ghsci.settings.deployment import DeploymentConfig

_NAMESPACE = "ghsci"
"""Job namespace for every emitted event. Single-tenant v1; v2
multi-tenancy would parameterize this per project."""


class LineageEmitter(Protocol):
    """Pluggable emitter — production wires ``FileLineageEmitter``,
    tests wire ``InMemoryLineageEmitter``."""

    def emit(self, event: RunEvent) -> None: ...


class InMemoryLineageEmitter:
    """Test-only emitter that buffers events for inspection.

    Thread-safe so the orchestrator's dispatch thread can write
    without conflicting with the test thread that reads."""

    def __init__(self) -> None:
        self._events: list[RunEvent] = []
        self._lock = threading.Lock()

    def emit(self, event: RunEvent) -> None:
        with self._lock:
            self._events.append(event)

    @property
    def events(self) -> list[RunEvent]:
        with self._lock:
            return list(self._events)


class FileLineageEmitter:
    """Append-only JSONL emitter writing one event per line.

    Per-run isolation: each event lands in ``<file_path>/<run_id>.jsonl``. The
    event is serialized by the official ``Serde`` (the same serializer
    ``OpenLineageClient`` uses), so the on-disk JSON is exactly what an HTTP /
    Marquez transport would POST. The root directory is created once at
    construction; per-emit syscalls are open + write + close (atomic enough at
    v1's event volume)."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._lock = threading.Lock()
        self._root.mkdir(parents=True, exist_ok=True)

    def emit(self, event: RunEvent) -> None:
        target = self._root / f"{event.run.runId}.jsonl"
        with self._lock, target.open("a") as fp:
            fp.write(Serde.to_json(event) + "\n")


class NullLineageEmitter:
    """No-op emitter. Used when lineage is disabled or no transport
    is configured. Keeps the orchestrator's emission code path
    branch-free at the call site."""

    def emit(self, event: RunEvent) -> None:
        return None


def make_run_event(
    *,
    event_type: RunState,
    run_id: RunId,
    project_id: ProjectId,
    config_snapshot_id: ConfigSnapshotId,
    scenario_id: ScenarioId | None,
    code_version: str,
    trace_context: str | None = None,
    job: str = "data_preparation",
) -> RunEvent:
    """Build a run-level OpenLineage ``RunEvent`` with the architecture's standard
    facets (``parent`` for upstream trace linkage, ``ghsci_apply`` for project +
    snapshot + scenario context). Facets are plain custom-facet dicts, which the
    classic ``Run.facets`` dict carries verbatim; ``Serde`` omits ``None`` values
    on serialization per the spec, while the in-memory event object keeps them.
    ``job`` names the phase (the job is ``<job>.<project_id>``)."""
    producer = f"{_NAMESPACE}/{code_version}"
    facets: dict[str, Any] = {
        "ghsci_apply": {
            "_producer": producer,
            "_schemaURL": "https://docs.ghsci.org/lineage/ghsci_apply/v1",
            "project_id": str(project_id),
            "config_snapshot_id": str(config_snapshot_id),
            "scenario_id": str(scenario_id) if scenario_id is not None else None,
        }
    }
    if trace_context is not None:
        # W3C traceparent → OpenLineage parent facet (simplified; the full schema
        # would parse traceparent into trace_id + span_id). v1.x can refine.
        facets["parent"] = {
            "_producer": producer,
            "_schemaURL": "https://openlineage.io/spec/facets/1-0-0/ParentRunFacet.json",
            "trace_context": trace_context,
        }
    return RunEvent(
        eventType=event_type,
        eventTime=datetime.now(UTC).isoformat(),
        # ``Run`` validates runId is a UUID — ``RunId`` is one, so ``str()`` is safe.
        run=Run(runId=str(run_id), facets=facets),
        job=Job(
            namespace=_NAMESPACE,
            name=f"{job}.{project_id}",
            facets={},
        ),
        producer=producer,
    )


def event_type_for_status(status: RunStatus) -> RunState:
    """Map our run terminal status to OpenLineage's ``RunState``.

    ``COMPLETE`` covers ``succeeded`` and ``partial_success``; ``cancelled`` maps
    to ``ABORT``; everything else (terminal failure) maps to ``FAIL``."""
    if status in ("succeeded", "partial_success"):
        return RunState.COMPLETE
    if status == "cancelled":
        return RunState.ABORT
    return RunState.FAIL


def build_lineage_emitter(
    deployment: DeploymentConfig, *, strict: bool
) -> LineageEmitter:
    """Build the run-lineage emitter from ``deployment.lineage`` — the single
    source for transport→emitter selection.

    ``strict=True`` (API startup / composition root): fail fast on a misconfig so
    the operator fixes the deployment before serving — a transport the runtime
    can't honor raises rather than silently swapping in a buffer that loses events
    on process exit.

    ``strict=False`` (data-preparation worker subprocess): best-effort — lineage is
    observability and a misconfig must NOT stop data preparation, so any problem falls
    back to a no-op emitter.

    The two callers deliberately differ on exactly this axis; the transport
    mapping itself lives here, once."""
    transport = deployment.lineage.transport
    if not strict:
        try:
            if transport == "file" and deployment.lineage.file_path:
                return FileLineageEmitter(deployment.lineage.file_path)
        except Exception:  # noqa: BLE001 - never block the apply on lineage setup
            return NullLineageEmitter()
        return NullLineageEmitter()
    if transport == "file":
        file_path = deployment.lineage.file_path
        if file_path is None:
            raise ValueError(
                "DeploymentConfig.lineage.transport='file' requires "
                "DeploymentConfig.lineage.file_path to be set; got None."
            )
        return FileLineageEmitter(file_path)
    if transport == "http":
        # The official ``OpenLineageClient`` + ``HttpTransport`` makes this a thin
        # wrapper (the prior hand-rolled emitter couldn't POST at all); wiring the
        # endpoint/auth config is a v1.x slice. Until then, refuse loudly rather
        # than silently buffering to memory (events lost on process exit).
        raise NotImplementedError(
            "DeploymentConfig.lineage.transport='http' is not wired in v1; "
            "use 'file' (default) or wait for the v1.x HTTP emitter."
        )
    # Defensive: enum-validated by Pydantic, so unreachable. Keeps mypy + future
    # enum extensions sound.
    raise ValueError(f"unknown lineage transport: {transport!r}")


__all__ = [
    "FileLineageEmitter",
    "InMemoryLineageEmitter",
    "LineageEmitter",
    "NullLineageEmitter",
    "RunState",
    "build_lineage_emitter",
    "event_type_for_status",
    "make_run_event",
]
