"""DuckDB backend handles for the global + per-project tiers.

Per ``docs/architecture/02_DATABASE_ARCHITECTURE.md``:

- One global DuckDB file (``data/global.duckdb`` by default) holds
  ``projects``, ``project_config_snapshot``, ``runs``, ``tasks``.
- One DuckDB file per project (``data/projects/<project_id>/project.duckdb``)
  holds every ``catalog.*`` / ``curated.*`` / ``serving.*`` table.

Backends apply migrations on construction so the schema is ready
before the first repository call. Per-project backends are cached
per ``project_id`` to enforce DuckDB's single-writer semantics.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import duckdb

from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb.connection import open_connection
from ghsci.storage.duckdb.migrations import MigrationRunner
from ghsci.storage.duckdb.project_config import DuckdbProjectConfigRepository
from ghsci.storage.duckdb.run import DuckdbRunRepository
from ghsci.storage.duckdb.task import DuckdbTaskRepository
from ghsci.storage.ids import ProjectId

# Migrations ship as package data (per pyproject's
# tool.setuptools.package-data). Resolve via importlib.resources so the
# path is correct in both editable installs and wheel installs.
_PACKAGE_ROOT = resources.files("ghsci")
_GLOBAL_MIGRATIONS = Path(str(_PACKAGE_ROOT / "migrations" / "v1" / "global"))
_PROJECT_MIGRATIONS = Path(str(_PACKAGE_ROOT / "migrations" / "v1" / "project"))


def _resolve_global_path(deployment: DeploymentConfig) -> Path:
    return Path(deployment.storage.global_db_path)


def _resolve_project_path(deployment: DeploymentConfig, project_id: ProjectId) -> Path:
    return Path(deployment.storage.project_db_dir) / str(project_id) / "project.duckdb"


_PROJECT_PORT_NAMES: tuple[str, ...] = (
    "dataset_preset",
    "source_catalog",
    "ingestion_run",
    "ingestion_quarantine",
    "file_asset",
    "feature_type",
    "feature",
    "feature_relationship",
    "observation",
    "indicator_catalog",
    "indicator_result",
    "report_catalog",
    "report_run",
    "serving",
    "scenario",
)


class DuckdbProjectBackend:
    """Per-project DuckDB handle.

    All 15 per-project ports ship real DuckDB adapters as of M4 slice 7.
    Each port is wired explicitly so a Protocol drift between this
    surface and ``ghsci.storage.interfaces`` fails the contract tests.
    """

    @classmethod
    def port_names(cls) -> tuple[str, ...]:
        """v1 per-project port inventory (mirrors MemoryProjectBackend)."""
        return _PROJECT_PORT_NAMES

    def __init__(
        self,
        project_id: ProjectId,
        connection: duckdb.DuckDBPyConnection,
    ) -> None:
        self.project_id: ProjectId = project_id
        self._con: duckdb.DuckDBPyConnection = connection
        from ghsci.storage.duckdb.feature import DuckdbFeatureRepository
        from ghsci.storage.duckdb.feature_relationship import (
            DuckdbFeatureRelationshipRepository,
        )
        from ghsci.storage.duckdb.feature_type import DuckdbFeatureTypeRepository
        from ghsci.storage.duckdb.file_asset import DuckdbFileAssetRepository
        from ghsci.storage.duckdb.indicator_catalog import (
            DuckdbIndicatorCatalogRepository,
        )
        from ghsci.storage.duckdb.indicator_result import (
            DuckdbIndicatorResultRepository,
        )
        from ghsci.storage.duckdb.ingestion_quarantine import (
            DuckdbIngestionQuarantineRepository,
        )
        from ghsci.storage.duckdb.ingestion_run import DuckdbIngestionRunRepository
        from ghsci.storage.duckdb.observation import DuckdbObservationRepository
        from ghsci.storage.duckdb.report import (
            DuckdbReportCatalogRepository,
            DuckdbReportRunRepository,
        )
        from ghsci.storage.duckdb.scenario import DuckdbScenarioRepository
        from ghsci.storage.duckdb.serving import DuckdbServingRepository
        from ghsci.storage.duckdb.source_catalog import DuckdbSourceCatalogRepository
        from ghsci.storage.memory.dataset_preset import (
            InMemoryDatasetPresetRepository,
        )

        # dataset_preset reads from the in-process registry on both
        # backends in v1 (Layer A reference; the catalog.dataset_preset
        # DB table is reserved for the future PostgreSQL backend).
        self.dataset_preset: Any = InMemoryDatasetPresetRepository()
        self.source_catalog: Any = DuckdbSourceCatalogRepository(connection)
        self.ingestion_run: Any = DuckdbIngestionRunRepository(connection)
        self.ingestion_quarantine: Any = DuckdbIngestionQuarantineRepository(connection)
        self.file_asset: Any = DuckdbFileAssetRepository(connection)
        self.feature_type: Any = DuckdbFeatureTypeRepository(connection)
        self.scenario: Any = DuckdbScenarioRepository(connection)
        # Feature + Observation + FeatureRelationship overlay reads
        # need ScenarioRepository.
        self.feature: Any = DuckdbFeatureRepository(connection, self.scenario)
        self.feature_relationship: Any = DuckdbFeatureRelationshipRepository(
            connection, self.scenario
        )
        self.observation: Any = DuckdbObservationRepository(connection, self.scenario)
        self.indicator_catalog: Any = DuckdbIndicatorCatalogRepository(connection)
        self.indicator_result: Any = DuckdbIndicatorResultRepository(connection)
        self.report_catalog: Any = DuckdbReportCatalogRepository(connection)
        self.report_run: Any = DuckdbReportRunRepository(connection)
        self.serving: Any = DuckdbServingRepository(
            connection, feature_repo=self.feature
        )

    def apply_curated_write_batch(self, batch: Any) -> dict[str, list[Any]]:
        """Apply a ``CuratedWriteBatch`` atomically.

        Per ``05_DATA_PIPELINE.md`` "CuratedWriteBatch with
        relationships": features + observations + relationships
        produced by one loader step are written in a single
        transaction. The reentrant ``atomic()`` lets each underlying
        repo method keep its own atomic guard while this composer
        owns the outer commit/rollback.
        """
        from ghsci.storage.duckdb.transactions import atomic

        with atomic(self._con):
            features = self.feature.bulk_insert_features(batch.features)
            observations = self.observation.bulk_upsert_current_observations(
                batch.observations
            )
            relationships = self.feature_relationship.bulk_upsert_current_relationships(
                batch.relationships
            )
        return {
            "features": features,
            "observations": observations,
            "relationships": relationships,
        }


class DuckdbBackend:
    """Global-tier DuckDB handle.

    Owns the global DuckDB file + a per-project handle cache. M2
    documented per-project ``open_project_backend`` semantics; M4
    enforces them: only one ``DuckdbProjectBackend`` instance per
    ``project_id`` exists in the cache, matching DuckDB's single-
    writer-per-file constraint.

    **Threading caveat (Codex M6 review #11)**: this backend caches
    one ``duckdb.DuckDBPyConnection`` per global / per-project DB
    file. DuckDB connections are NOT thread-safe; concurrent
    ``execute()`` calls on the same connection from different
    threads can race on cursor state.

    v1 lives within this constraint by relying on the architecture's
    single-user single-process deployment shape: the only realistic
    cross-thread concurrency in v1 is "API request thread + one
    dispatch thread for the active run". Atomic
    ``open_run_if_none_in_flight`` + ``apply_concurrency_per_project=1``
    serialize concurrent applies at the DB level. Concurrent reads
    (``GET /runs/{id}`` etc.) on the same connection while the
    dispatch thread writes are tolerated as a v1 accepted risk;
    the architecture's single-tenant single-machine v1 framing
    expects negligible concurrent traffic.

    v1.x will move dispatch onto its own per-thread connections so
    the surface is hardened before opening v2 multi-user. That
    refactor touches every adapter and is intentionally deferred —
    Codex round 11 surfaced the risk; the architecture's deployment
    framing accepts it for v1.
    """

    def __init__(self, deployment: DeploymentConfig) -> None:
        self._deployment = deployment

        global_path = _resolve_global_path(deployment)
        self._global_con: duckdb.DuckDBPyConnection = open_connection(
            global_path, deployment=deployment
        )
        MigrationRunner(self._global_con).apply_directory(_GLOBAL_MIGRATIONS)

        self.project_config: Any = DuckdbProjectConfigRepository(self._global_con)
        self.run: Any = DuckdbRunRepository(self._global_con)
        self.task: Any = DuckdbTaskRepository(self._global_con)

        self._project_backends: dict[ProjectId, DuckdbProjectBackend] = {}
        # Guards first-open of a project's cache entry. A map viewport fires many
        # concurrent requests (manifest + region bbox + tiles) — without this two
        # threads could both miss the cache and both open a connection + run
        # migrations on the same file, leaking the loser's connection.
        self._project_backends_lock = threading.Lock()

    def open_project_backend(self, project_id: ProjectId) -> DuckdbProjectBackend:
        # Fast path: dict.get is atomic under the GIL, so a cache hit needs no lock.
        cached = self._project_backends.get(project_id)
        if cached is not None:
            return cached

        with self._project_backends_lock:
            # Re-check under the lock (another thread may have opened it).
            cached = self._project_backends.get(project_id)
            if cached is not None:
                return cached
            return self._open_project_backend_locked(project_id)

    def _open_project_backend_locked(
        self, project_id: ProjectId
    ) -> DuckdbProjectBackend:
        path = _resolve_project_path(self._deployment, project_id)
        con = open_connection(path, deployment=self._deployment)
        MigrationRunner(con).apply_directory(_PROJECT_MIGRATIONS)
        backend = DuckdbProjectBackend(project_id, con)
        # Per-project ingestion_run reconciliation pairs with the
        # global-tier pass in ``api.app.create_app``. Gated on the
        # SAME deployment setting (Codex M6 review #10): in a
        # multi-worker deployment with the knob off, this would
        # otherwise still clobber another worker's active
        # ``running`` ingestion rows the first time this worker
        # opens the project. See ``02_DATABASE_ARCHITECTURE.md``
        # "Cross-DB references and transaction policy".
        if self._deployment.executor.reconcile_orphaned_at_startup:
            backend.ingestion_run.reconcile_orphaned()
        self._project_backends[project_id] = backend
        return backend

    def open_apply_atomic(
        self,
        project_id: ProjectId,
        config: Any,
        *,
        intent_json: dict[str, Any],
        scenario_id: Any,
        created_by: str,
        code_version: str,
        trace_context: str | None,
    ) -> tuple[Any, Any, bool]:
        """Atomically: check for in-flight + (if none) create snapshot
        + open run. Returns ``(run_row, snapshot, was_opened)``.

        Codex M6 review #23: previously snapshot creation happened
        before the ownership gate. A race-loser inserted a snapshot
        for a config it never owned, polluting history and consuming
        ``config_version``. Folding both writes into one transaction
        means a 409 path inserts NOTHING — neither snapshot nor run.

        On the in-flight branch, the existing run's snapshot is
        returned so callers can still produce the replay/conflict
        response without a follow-up read.
        """
        from uuid import uuid4

        from ghsci.storage.duckdb.transactions import atomic
        from ghsci.storage.ids import RunId
        from ghsci.storage.interfaces.project_config import UnknownProjectError

        with atomic(self._global_con):
            existing = self.run.find_in_flight(project_id, scenario_id)
            if existing is not None:
                existing_snap = self.project_config.get_snapshot(
                    existing.config_snapshot_id
                )
                return existing, existing_snap, False
            # Codex M6 review #25: project-row insert moved INSIDE
            # the gate so race-losers cannot mutate project intent
            # before learning they lost. Idempotent on project_id;
            # ``save_intent`` is a no-op when codename/name are
            # unchanged. For the first apply only the gate winner
            # gets to write the project row.
            try:
                self.project_config.get_project(project_id)
            except UnknownProjectError:
                self.project_config.save_intent(project_id, config)
            snapshot = self.project_config.create_snapshot(
                project_id, config, source="api", code_version=code_version
            )
            run_id = uuid4()
            now = datetime.now(UTC)
            self._global_con.execute(
                "INSERT INTO runs "
                "(id, project_id, config_snapshot_id, kind, intent_json, "
                " scenario_id, status, created_by, code_version, "
                " trace_context, created_at) "
                "VALUES (?, ?, ?, 'apply', ?, ?, 'pending', ?, ?, ?, ?)",
                [
                    run_id,
                    project_id,
                    snapshot.id,
                    json.dumps(intent_json),
                    scenario_id,
                    created_by,
                    code_version,
                    trace_context,
                    now,
                ],
            )
        run_row = self.run.get(RunId(run_id))
        return run_row, snapshot, True

    def close(self) -> None:
        """Close the global connection + every cached per-project handle."""

        for backend in self._project_backends.values():
            backend._con.close()  # noqa: SLF001 — internal cleanup
        self._project_backends.clear()
        self._global_con.close()

    # Context-manager + best-effort __del__ safety net so a forgotten
    # close() doesn't leak DuckDB file handles in long-running
    # processes (FastAPI lifespan, scripts, tests).
    def __enter__(self) -> DuckdbBackend:
        return self

    def __exit__(self, *_exc_info: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            # __del__ must never raise; the connection may already be
            # gone if Python is shutting down.
            pass


__all__ = ["DuckdbBackend", "DuckdbProjectBackend"]
