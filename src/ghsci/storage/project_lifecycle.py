"""Filesystem lifecycle for a project's on-disk state.

Extracted from ``storage/duckdb/backend.py`` per ADR 0003 §6.1. ``GlobalBackend``
declares ``open_project_backend`` / ``reset_project`` / the deletion primitives and the
DuckDB backend implemented them partly by calling ``shutil.rmtree`` on project
directories. That is project-tier filesystem work, and a *control plane* — whose
job is "what should execute and what is current" — has no business inheriting it
just because both happen to hang off the same handle. The SQLite control plane
would otherwise have acquired an rmtree it can never legitimately call.

What lives here is only the part that is genuinely about files: where a project's
directories are, and the two removal policies. Deciding *which rows* to delete and
*when* to close a connection stays with the backend that owns them, because that
ordering is database-specific (ADR 0003 D19).

The two policies differ in exactly one way, and the difference is deliberate:

* :meth:`remove_all` wipes everything, diagnostics included. The project is being
  deleted, so there is nothing left for its incident records to explain.
* :meth:`remove_data_keeping_diagnostics` preserves ``artifacts/<id>/runs/``.
  Reset is the recovery action for precisely the failures those logs explain, so
  deleting them would destroy the evidence that justified the reset — and the
  incident rows that survive a reset point at these files by URI.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import ProjectId

# Kept beside the per-run diagnostics it names, so the reset policy below and the
# writer that produces the directory cannot drift apart silently.
DIAGNOSTICS_DIRNAME = "runs"


class ProjectLifecycle:
    """Locate and remove a project's on-disk state."""

    def __init__(self, deployment: DeploymentConfig) -> None:
        self._deployment = deployment

    # --- Locations --------------------------------------------------

    def project_dir(self, project_id: ProjectId) -> Path:
        """The directory holding the project's analytical database."""

        return Path(self._deployment.storage.project_db_dir) / str(project_id)

    def artifacts_dir(self, project_id: ProjectId) -> Path:
        """The project's durable artifact directory."""

        return Path(self._deployment.storage.data_dir) / "artifacts" / str(project_id)

    def grid_dir(self, project_id: ProjectId) -> Path:
        """The files of the project's grid layers (ADR 0028)."""

        return self.artifacts_dir(project_id) / "grid"

    # --- Removal ----------------------------------------------------

    def remove_all(self, project_id: ProjectId) -> None:
        """Remove the project's database contents and every artifact.

        The ``flock`` sidecars survive, for the same reason the reset path keeps
        them (:meth:`remove_data_keeping_diagnostics`) and even though this
        project is going away: the caller is *holding* those locks across this
        wipe, an ``flock`` lives on an inode, and unlinking the file leaves the
        holder locking an unnamed inode while the next acquirer creates a fresh
        one and excludes nobody. Both openers here re-create what they need
        (``LifecycleLock`` does ``mkdir(parents=True)`` + ``O_CREAT``), so a read
        arriving mid-wipe would take a lock on a brand-new inode while artifacts
        are still being deleted. :meth:`remove_project_dir` finishes the job once
        the caller has let go.

        ``ignore_errors`` throughout: the caller has already committed the
        deletion of the logical project, and per ADR 0003 D19 a filesystem
        failure must not resurrect it. A leftover directory is reported as a
        cleanup incident and retried, never rolled back into an existing project.
        """

        self._remove_dir_contents_keeping_locks(self.project_dir(project_id))
        shutil.rmtree(self.artifacts_dir(project_id), ignore_errors=True)

    def remove_project_dir(self, project_id: ProjectId) -> None:
        """Drop the now lock-only project directory.

        Safe only once the caller has released its claims — which is also the
        proof that nobody else held them."""

        shutil.rmtree(self.project_dir(project_id), ignore_errors=True)

    @staticmethod
    def _remove_dir_contents_keeping_locks(directory: Path) -> None:
        """Empty ``directory`` but leave this project's ``flock`` sidecars in place.

        See :meth:`remove_data_keeping_diagnostics` for why deleting a locked file
        is worse than leaving it: the lock survives on an unnamed inode and stops
        excluding anyone. The files are a few bytes of coordination metadata.
        """
        from ghsci.storage.project_lease import is_lease_sidecar

        if not directory.exists():
            return
        for child in directory.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            elif not is_lease_sidecar(child):
                child.unlink(missing_ok=True)

    def remove_data_keeping_diagnostics(self, project_id: ProjectId) -> None:
        """Remove the project's data but keep per-run diagnostics.

        The project survives this, so its failure evidence has to as well. Loader
        artifacts live in sibling per-integration-role directories, so nothing
        besides ``runs/`` is preserved.

        The ownership lock files survive too, and that is load-bearing rather than
        tidy: an ``flock`` is held on an *inode*, so unlinking a locked file leaves
        the holder locking an unnamed inode while the next acquirer creates a fresh
        one and takes a lock that excludes nobody. Two owners, no error, and the
        first symptom is corruption. The project keeps its identity across a reset,
        so its locks must keep theirs.
        """

        self._remove_dir_contents_keeping_locks(self.project_dir(project_id))

        artifacts = self.artifacts_dir(project_id)
        if not artifacts.exists():
            return
        for child in artifacts.iterdir():
            if child.name == DIAGNOSTICS_DIRNAME:
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        # Nothing worth preserving: drop the now-empty root so behaviour matches
        # a full wipe when the project has no diagnostics. The observable
        # difference stays confined to the case that motivated the exception —
        # a run whose failure evidence still exists.
        try:
            next(artifacts.iterdir())
        except StopIteration:
            artifacts.rmdir()


__all__ = ["DIAGNOSTICS_DIRNAME", "ProjectLifecycle"]
