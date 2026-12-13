"""The SQLite control-plane handle.

Owns the connection, applies the clean control-plane baseline, and exposes the
authoritative project, workflow, incident, manifest, and cache repositories.

It also does **not** own project-tier lifecycle. ``GlobalBackend`` currently
declares ``open_project_backend`` / ``delete_project`` / ``reset_project`` and
the ``shutil.rmtree`` of project directories, which is DuckDB-project-tier work
that a control plane has no business inheriting — ADR 0003 §6.1 requires it
extracted into a ``ProjectLifecycle`` collaborator instead.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path

from ghsci.settings import DeploymentConfig
from ghsci.storage._migrations import MigrationError
from ghsci.storage.sqlite.connection import open_connection
from ghsci.storage.sqlite.migrations import CONTROL_MIGRATIONS, MigrationRunner
from ghsci.storage.sqlite.repositories import (
    SqliteCacheCatalogRepository,
    SqliteIncidentRepository,
    SqliteIsolationRepository,
    SqlitePhaseOutputRepository,
    SqliteProjectConfigRepository,
    SqliteProjectDeletionRepository,
    SqliteProjectLayersManifestRepository,
    SqliteProjectSecretRepository,
    SqliteRegionThumbnailRepository,
    SqliteUserStorageUsageRepository,
    SqliteWorkflowRepository,
)
from ghsci.storage.sqlite.repositories.cache_catalog import backfill_osm_pins
from ghsci.storage.sqlite.repositories.gtfs_pin_seed import backfill_gtfs_pins
from ghsci.storage.sqlite.transaction import atomic


def default_control_db_path(deployment: DeploymentConfig) -> Path:
    """Where the control plane lives for ``deployment``.

    Derived from the configured data directory rather than from
    ``storage.global_db_path``: that setting names a ``.duckdb`` file, and
    pointing SQLite at it would be a confusing half-migration on disk.
    """

    return Path(deployment.storage.data_dir) / "global.sqlite"


class SqliteControlPlane:
    """Global control-plane handle backed by SQLite."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        # ``discover_migrations`` returns [] for a directory that isn't there,
        # so a mistyped path opens a database with no tables and fails much
        # later as "no such table". Fail here, where the cause is visible.
        if not CONTROL_MIGRATIONS.is_dir():
            raise MigrationError(
                f"control-plane migrations directory not found: {CONTROL_MIGRATIONS}"
            )
        self._con = open_connection(self._path)
        applied = MigrationRunner(self._con).apply_directory(CONTROL_MIGRATIONS)
        if not applied and not self._has_baseline():
            raise MigrationError(
                f"no migrations applied from {CONTROL_MIGRATIONS} and the "
                "baseline schema is absent"
            )
        backfill_osm_pins(self._con)
        backfill_gtfs_pins(self._con)

        self.project_config = SqliteProjectConfigRepository(self._con)
        self.cache_catalog = SqliteCacheCatalogRepository(self._con)
        self.incident = SqliteIncidentRepository(self._con)
        self.isolation = SqliteIsolationRepository(self._con)
        self.project_layers_manifest = SqliteProjectLayersManifestRepository(self._con)
        self.project_deletion = SqliteProjectDeletionRepository(self._con)
        self.project_secret = SqliteProjectSecretRepository(self._con)
        self.workflow = SqliteWorkflowRepository(self._con)
        self.phase_output = SqlitePhaseOutputRepository(self._con)
        self.user_usage = SqliteUserStorageUsageRepository(self._con)
        self.region_thumbnail = SqliteRegionThumbnailRepository(self._con)

    @classmethod
    def for_deployment(cls, deployment: DeploymentConfig) -> SqliteControlPlane:
        return cls(default_control_db_path(deployment))

    def delete_project_records(self, project_id: str) -> bool:
        """Remove everything this control plane holds for one project.

        The mirror row plus its whole cascade, the isolation records and the
        project's sealed secrets — one call, idempotent, absent-is-success.
        Callers get a single seam instead of remembering several repositories in
        the right order, which is how the isolation records ended up being
        deleted on the project route while the mirror row was not.

        Returns whether a mirror row was actually removed.
        """

        from uuid import UUID

        from ghsci.storage.ids import ProjectId

        self.isolation.delete_isolation_records_for_project(project_id)
        # No foreign key to projects (0010), so not in its cascade.
        self.project_secret.delete_for_project(ProjectId(UUID(project_id)))
        return self.project_config.delete_project_if_present(
            ProjectId(UUID(project_id))
        )

    def purge_global_state(self) -> None:
        """Delete every mutable control-plane row, preserving the schema ledger.

        The control plane is deliberately retained by an online factory reset,
        so clearing only PostgreSQL/DuckDB and the filesystem is not a reset: a
        mirrored project or deletion operation left here can still block a new
        template instantiation. Direct table deletes are intentional. Iterating
        only projects would miss the standalone deletion, cache-lease, and usage
        ledgers whose entire purpose is to outlive another row or process.

        The workflow graph contains a RESTRICT cycle: phase_runs.reused_output_id
        points at phase_outputs, while each output points back at its phase
        run. Null that one nullable pointer first, then delete child-first in
        one transaction. project_phase_state also retains output ids, but it is
        deleted BEFORE phase_outputs, and nulling its pointers is not an option:
        ``current_output_id`` is NOT NULL and ``invalidated_by_output_id`` is
        CHECK-paired with ``stale_since`` — the UPDATE that tried failed the
        deployment's factory reset with an IntegrityError after PostgreSQL had
        already been purged. A failure rolls the whole control-plane purge back
        and the factory-reset endpoint remains safely retryable.
        """

        with atomic(self._con):
            self._con.execute("UPDATE phase_runs SET reused_output_id = NULL")

            for table in (
                "workflow_phase_invalidations",
                "project_phase_state",
                "phase_outputs",
                # Cascades phase/task rows, dependencies, attempts and
                # performance rows.
                "workflow_runs",
                "incidents",
                "cache_project_sources",
                # Cascades transfer assets.
                "ownership_transfer_operation",
                "legacy_upload_mapping",
                "project_layers_manifest",
                "project_config_snapshot",
                "projects",
                # No FK to projects by design: this ledger outlives them.
                "project_deletion_operation",
                # No FK to projects either (0010).
                "project_secret",
                "cache_leases",
            ):
                self._con.execute(f'DELETE FROM "{table}"')  # noqa: S608 - table from the tuple above

            # The active-generation selector and generation parent form the
            # cache catalog's own deferred cycle.
            self._con.execute("UPDATE cache_artifacts SET active_generation_id = NULL")
            self._con.execute("DELETE FROM cache_artifacts")
            self._con.execute("DELETE FROM cache_sources")
            self._con.execute("DELETE FROM user_storage_usage")

    @property
    def path(self) -> Path:
        return self._path

    def _has_baseline(self) -> bool:
        """True when the baseline tables are present (a re-opened database)."""

        row = self._con.execute(
            "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = ?",
            ("projects",),
        ).fetchone()
        return bool(row[0])

    def unit_of_work(self) -> AbstractContextManager[None]:
        """One transaction spanning several repositories.

        The repositories' own ``atomic()`` calls nest inside this without
        opening a second transaction, so a caller can compose writes across
        them and still get one commit.
        """

        return atomic(self._con)

    def integrity_check(self) -> list[str]:
        """Run SQLite's own consistency checks; empty list means healthy.

        Both checks matter and they answer different questions:
        ``foreign_key_check`` finds rows whose references dangle,
        ``integrity_check`` finds structural damage to the file itself.
        """

        problems: list[str] = [
            f"foreign_key_check: {tuple(row)}"
            for row in self._con.execute("PRAGMA foreign_key_check").fetchall()
        ]
        problems += [
            f"integrity_check: {row[0]}"
            for row in self._con.execute("PRAGMA integrity_check").fetchall()
            if row[0] != "ok"
        ]
        return problems

    def close(self) -> None:
        # WAL leaves a -wal sidecar until a checkpoint; truncating on close
        # keeps a copied or archived database file self-contained, which the
        # cutover's archive step depends on.
        from ghsci.storage.sqlite.connection import close_connection

        close_connection(self._con)


__all__ = ["SqliteControlPlane", "default_control_db_path"]
