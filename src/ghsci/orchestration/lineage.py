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
  downstream catalog lookups;
- ``ghsci_software`` naming the software the run computed with, version by
  version (``_code_identity.software_versions``).

Terminal events also name the run's datasets. Inputs are the files the data it
read was loaded from (:func:`input_datasets`: each file's SHA-256 as its dataset
version, with the OpenStreetMap replication time and the population dataset's
DOI where they are known). Outputs are the result sets it computed
(:func:`output_datasets`: the result set id as the version, with the methodology
it was computed under).

Transport is pluggable via the ``LineageEmitter`` Protocol — production writes one
JSONL file per run under ``DeploymentConfig.lineage.file_path``; the test fixture
uses ``InMemoryLineageEmitter`` for inspectable assertions. An HTTP transport
(POST to a Marquez/etc. endpoint) is now a thin wrapper over the official
``OpenLineageClient`` + ``HttpTransport`` — reserved as a v1.x slice.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from openlineage.client.run import (
    InputDataset,
    Job,
    OutputDataset,
    Run,
    RunEvent,
    RunState,
)
from openlineage.client.serde import Serde

from ghsci.loaders.builtins._population_dataset_registry import (
    population_certification,
)
from ghsci.loaders.builtins.osm_assets import PREPARED_OSM_METADATA_KEY
from ghsci.storage.ids import (
    ConfigSnapshotId,
    ProjectId,
    RunId,
    ScenarioId,
)
from ghsci.storage.interfaces.run import RunKind, RunStatus

if TYPE_CHECKING:
    from ghsci.settings.deployment import DeploymentConfig

_NAMESPACE = "ghsci"
"""Job namespace for every emitted event. Single-tenant v1; v2
multi-tenancy would parameterize this per project."""

_FILE_NAMESPACE = "file"
"""Dataset namespace of a local file (OpenLineage naming: ``file``, the path)."""

_VERSION_FACET = (
    "https://openlineage.io/spec/facets/1-0-1/DatasetVersionDatasetFacet.json"
)

_DOI = re.compile(r"doi:\s*(10\.\d{4,9}/[^\s,;]+)", re.IGNORECASE)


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
    job: RunKind,
    software: Mapping[str, str] | None = None,
    inputs: Iterable[InputDataset] = (),
    outputs: Iterable[OutputDataset] = (),
) -> RunEvent:
    """Build a run-level OpenLineage ``RunEvent`` with the architecture's standard
    facets (``parent`` for upstream trace linkage, ``ghsci_apply`` for project +
    snapshot + scenario context, ``ghsci_software`` for ``software``). Facets are
    plain custom-facet dicts, which the classic ``Run.facets`` dict carries
    verbatim; ``Serde`` omits ``None`` values on serialization per the spec, while
    the in-memory event object keeps them. ``job`` is the run's kind (the job is
    ``<job>.<project_id>``); ``inputs`` and ``outputs`` are its datasets."""
    producer = lineage_producer(code_version)
    facets: dict[str, Any] = {
        "ghsci_apply": {
            "_producer": producer,
            "_schemaURL": "https://docs.ghsci.org/lineage/ghsci_apply/v1",
            "project_id": str(project_id),
            "config_snapshot_id": str(config_snapshot_id),
            "scenario_id": str(scenario_id) if scenario_id is not None else None,
        }
    }
    if software is not None:
        facets["ghsci_software"] = {
            "_producer": producer,
            "_schemaURL": "https://docs.ghsci.org/lineage/ghsci_software/v1",
            "versions": dict(software),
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
        inputs=list(inputs),
        outputs=list(outputs),
    )


def lineage_producer(code_version: str) -> str:
    """The ``producer`` of every event and facet this deployment emits."""
    return f"{_NAMESPACE}/{code_version}"


def input_datasets(
    project_backend: Any, *, ingestion_runs: Iterable[Any], producer: str
) -> list[InputDataset]:
    """The files ``ingestion_runs`` loaded, one dataset per file.

    A run's files are the raw-zone assets registered under it, its fetched raw
    asset (from its output manifest) and the files its parameters name. The last
    two matter because an asset row is registered once per path: a cached
    download or a raster read again by a later run keeps the run that first
    registered it. The OpenStreetMap replication time comes from the run's
    prepared extract and the DOI from the population dataset it was certified
    as; either is left out when unknown."""
    assets = {
        a.storage_uri: a for a in project_backend.file_asset.list_assets(zone="raw")
    }
    manifests = getattr(project_backend, "loader_manifest", None)
    datasets: dict[str, InputDataset] = {}
    for run in ingestion_runs:
        manifest = (
            manifests.get_manifest(str(run.id)) if manifests is not None else None
        )
        uris = {uri for uri, a in assets.items() if a.ingestion_run_id == run.id}
        uris.update(_parameter_paths(run.parameters_json))
        raw = getattr(manifest, "raw_asset_json", None) or {}
        if raw.get("path"):
            uris.add(str(raw["path"]))
        provenance = {
            "replication_timestamp": _replication_timestamp(manifest),
            "doi": _doi(run.details_json),
            "ingestion_run_id": str(run.id),
            "source_id": str(run.source_id),
        }
        for uri in sorted(uris):
            if uri in assets and uri not in datasets:
                datasets[uri] = _input_dataset(assets[uri], provenance, producer)
    return list(datasets.values())


def _input_dataset(
    asset: Any, provenance: dict[str, Any], producer: str
) -> InputDataset:
    facets: dict[str, Any] = {
        "ghsci_input": {
            "_producer": producer,
            "_schemaURL": "https://docs.ghsci.org/lineage/ghsci_input/v1",
            "sha256": asset.sha256,
            "size_bytes": asset.size_bytes,
            "format": asset.format,
            "fetched_from": (asset.metadata_json or {}).get("fetched_from"),
            **provenance,
        }
    }
    if asset.sha256:
        facets["version"] = {
            "_producer": producer,
            "_schemaURL": _VERSION_FACET,
            "datasetVersion": asset.sha256,
        }
    return InputDataset(
        namespace=_FILE_NAMESPACE, name=asset.storage_uri, facets=facets
    )


def _parameter_paths(parameters: dict[str, Any]) -> list[str]:
    """The input files a loader's parameters name (a raster, timetables, a
    region file)."""
    paths: list[Any] = [parameters.get("source_path")]
    paths += parameters.get("feed_paths") or []
    region_file = parameters.get("file")
    if isinstance(region_file, dict):
        paths.append(region_file.get("path"))
    return [str(p) for p in paths if isinstance(p, str) and p]


def _replication_timestamp(manifest: Any) -> str | None:
    standardized = getattr(manifest, "standardized_asset_json", None) or {}
    prepared = (standardized.get("metadata_json") or {}).get(PREPARED_OSM_METADATA_KEY)
    value = (
        prepared.get("source_replication_timestamp")
        if isinstance(prepared, dict)
        else None
    )
    return value if isinstance(value, str) else None


def _doi(details: dict[str, Any]) -> str | None:
    citation = population_certification(details or {}).get("citation")
    match = _DOI.search(citation) if isinstance(citation, str) else None
    return match.group(1) if match else None


def output_datasets(
    project_backend: Any,
    *,
    project_id: ProjectId,
    result_set_ids: Iterable[Any],
    producer: str,
) -> list[OutputDataset]:
    """One dataset per result set: an indicator's results for the project (under
    its scenario and travel mode), versioned by the result set's id and carrying
    the methodology the worker stamped on it."""
    datasets: list[OutputDataset] = []
    for result_set_id in result_set_ids:
        rs = project_backend.indicator_result.get_result_set(result_set_id)
        scope = [str(project_id)]
        if rs.scenario_id is not None:
            scope += ["scenario", str(rs.scenario_id)]
        scope.append("indicator_result")
        if rs.network_mode:
            scope.append(rs.network_mode)
        datasets.append(
            OutputDataset(
                namespace=_NAMESPACE,
                name="/".join([*scope, rs.indicator_slug]),
                facets={
                    "version": {
                        "_producer": producer,
                        "_schemaURL": _VERSION_FACET,
                        "datasetVersion": str(rs.id),
                    },
                    "ghsci_result_set": {
                        "_producer": producer,
                        "_schemaURL": "https://docs.ghsci.org/lineage/ghsci_result_set/v1",
                        "result_set_id": str(rs.id),
                        "indicator_slug": rs.indicator_slug,
                        "scenario_id": (
                            str(rs.scenario_id) if rs.scenario_id is not None else None
                        ),
                        "network_mode": rs.network_mode,
                        "input_fingerprint": rs.input_fingerprint,
                        "methodology": (rs.lineage_json or {}).get("methodology"),
                    },
                },
            )
        )
    return datasets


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
    "input_datasets",
    "lineage_producer",
    "make_run_event",
    "output_datasets",
]
