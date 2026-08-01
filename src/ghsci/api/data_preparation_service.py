"""Prepare data ingestion — pre-dispatch phases of POST /data-preparation/run.

Extracted from the route handler so the phases (validate+stage -> identity ->
immutability -> in-flight -> atomic open) are one legible, unit-testable unit and
the route is left with idempotency + dispatch. ``prepare_data_preparation`` returns a typed
outcome:

- ``DataPreparationPlan`` — this request owns a newly opened run; the route dispatches it.
- ``ExistingDataPreparation`` — a run with the same identity is already in flight; the
  route returns its 202 (and caches it under the Idempotency-Key).
- raises ``InFlightConfigConflictError`` (a DIFFERENT identity is in flight) or
  ``UnresolvableConfigError`` (immutable codename/name) after cleaning up any
  staged source copies.

Idempotency-store writes stay in the route (request-scoped); ``prepare_data_preparation``
only owns the DB + filesystem side, so it is testable without HTTP.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from ghsci._hashing import tagged_digest
from ghsci.api.errors import InFlightConfigConflictError
from ghsci.catalog.resolution import hash_project_config
from ghsci.code_version import code_version
from ghsci.orchestration.resolver import (
    StaticApplyConfigResult,
    UnresolvableConfigError,
    validate_static_apply_config,
)
from ghsci.settings.project_config import ProjectConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.project_config import UnknownProjectError

_log = logging.getLogger(__name__)


def data_preparation_identity(config_hash: str, content_sha256: str | None) -> str:
    """Apply identity = config_hash folded with the staged source-file content
    fingerprint. With the sandbox off (no content_sha256) the identity equals
    the config_hash (v1 dev-mode behaviour), so the in-flight comparison needs no
    new snapshot row. Same path + different bytes used to collide on the
    pre-staging config_hash (Codex M6 review #14)."""
    if content_sha256 is None:
        return config_hash
    return tagged_digest("data_preparation", config_hash, content_sha256)


def cleanup_staged(staged_paths: list[str]) -> None:
    """Best-effort unlink of staged source copies. Non-owner exits (in-flight
    replay, 409 conflict, immutable reject) call this so a retry doesn't leave a
    staged copy per attempt; the owner path hands the copies to the orchestrator
    (which unlinks them at terminal status)."""
    for path_str in staged_paths:
        try:
            Path(path_str).unlink(missing_ok=True)
        except OSError:
            # Best-effort — operator visibility comes through the staging dir's
            # eventual TTL cleanup (v1.x).
            pass


@dataclass
class DataPreparationPlan:
    """This request owns a freshly-opened run; the route dispatches it (Phase 5)."""

    run_row: Any
    snapshot: Any
    static_apply: StaticApplyConfigResult
    staged_paths: list[str]
    request_identity: str


@dataclass
class ExistingDataPreparation:
    """A same-identity apply is already in flight; the route returns its 202."""

    existing_run: Any
    existing_snap: Any


def _reject_conflict(
    staged_paths: list[str],
    *,
    in_flight_run_id: Any,
    in_flight_identity: Any,
    request_identity: str,
    project_pid: ProjectId,
) -> NoReturn:
    """A same-project apply with a DIFFERENT identity is already in flight -> 409.
    Clean the staged copy first; the route's ``except`` discards the
    idempotency reservation."""
    cleanup_staged(staged_paths)
    _log.info(
        "apply rejected for project %s: in-flight run %s holds a different "
        "config identity",
        project_pid,
        in_flight_run_id,
    )
    raise InFlightConfigConflictError(
        in_flight_run_id=str(in_flight_run_id),
        in_flight_config_hash=in_flight_identity,
        request_config_hash=request_identity,
    )


@dataclass
class PreparedInputs:
    """Everything a data-preparation execution needs before a record exists.

    Split out so the workflow model can use it: a phase run is created by the
    workflow that planned it, so nothing on that path may open a second
    execution record — but the staging, validation and identity work is
    identical either way, and duplicating it would mean two places deciding
    whether an upload is inside the sandbox.
    """

    static_apply: StaticApplyConfigResult
    staged_paths: list[str]
    request_identity: str


def prepare_data_preparation_inputs(
    *,
    config: ProjectConfig,
    paths: Any,
    repo: Any,
    project_pid: ProjectId,
    identity_tag: str = "data_preparation",
) -> PreparedInputs:
    """Validate, stage, and compute the request identity. Opens no run.

    Raises ``UnresolvableConfigError`` if the project exists under a different
    codename or name, and cleans up anything it staged before doing so — a
    rejected request must not leave files behind.
    """

    # ---- Phase 1: backend-free static validation + staging -------------
    # Validate region kind / source_path / sandbox BEFORE any DB mutation; with
    # uploads_dir set, staging the file here gives the content fingerprint the
    # in-flight identity folds in.
    static_apply = validate_static_apply_config(
        config,
        uploads_dir=paths.uploads_dir,
        uploads_max_size_bytes=paths.uploads_max_size_bytes,
        staging_dir=paths.staging_dir,
    )
    staged_paths = list(static_apply.staged_paths)
    _canonical, config_hash = hash_project_config(config)
    request_identity = data_preparation_identity(
        config_hash, static_apply.content_sha256
    )
    if identity_tag != "data_preparation":
        request_identity = tagged_digest(identity_tag, request_identity)

    # ---- Phase 2a: project identity immutability check ----------------
    # codename/name are immutable post-creation. Reject up front, before any DB
    # mutation, so a rename cannot strand a run that would never dispatch.
    try:
        existing_project = repo.get_project(project_pid)
        if (
            existing_project.codename != config.codename
            or existing_project.name != config.name
        ):
            cleanup_staged(staged_paths)
            _log.info(
                "apply rejected for project %s: codename/name are immutable "
                "post-creation",
                project_pid,
            )
            raise UnresolvableConfigError(
                f"project {project_pid} already exists with "
                f"codename={existing_project.codename!r} "
                f"name={existing_project.name!r}; v1 treats these as immutable "
                "post-creation. Reapply with the existing values or create a "
                "new project."
            )
    except UnknownProjectError:
        # Brand-new project — the caller's open path will insert it.
        pass

    return PreparedInputs(
        static_apply=static_apply,
        staged_paths=staged_paths,
        request_identity=request_identity,
    )


def prepare_data_preparation(
    *,
    config: ProjectConfig,
    paths: Any,
    backend: GlobalBackend,
    repo: Any,
    project_pid: ProjectId,
    force_refresh: bool,
    trace_context: str | None,
    run_kind: str = "data_preparation",
    identity_tag: str = "data_preparation",
    extra_intent: dict[str, Any] | None = None,
) -> DataPreparationPlan | ExistingDataPreparation:
    """Run the backend-touching pre-dispatch phases (see module docstring).

    ``backend`` is the global ``StorageBackend`` (runs + ``open_apply_atomic``);
    ``repo`` is the ``ProjectConfigRepository`` (project + snapshot reads). All
    non-owner exits clean up staged source copies; the owner exit hands them off
    via ``DataPreparationPlan.staged_paths``.
    """
    prepared = prepare_data_preparation_inputs(
        config=config,
        paths=paths,
        repo=repo,
        project_pid=project_pid,
        identity_tag=identity_tag,
    )
    static_apply = prepared.static_apply
    staged_paths = prepared.staged_paths
    request_identity = prepared.request_identity

    # ---- Phase 2b: in-flight check on the FULL identity ---------------
    # Different identity (config OR content) -> 409. Same identity -> idempotent
    # retry, return the existing run. A missing identity_hash can only come from
    # a non-API direct repository caller; we deliberately let it miss and surface
    # a 409 (no backwards-compat in-flight shape to coddle — Codex M6 review #19).
    existing = backend.run.find_in_flight(project_pid, scenario_id=None)
    if existing is not None:
        existing_snap = repo.get_snapshot(existing.config_snapshot_id)
        existing_identity = existing.intent_json.get("identity_hash")
        if existing_identity != request_identity:
            _reject_conflict(
                staged_paths,
                in_flight_run_id=existing.id,
                in_flight_identity=existing_identity,
                request_identity=request_identity,
                project_pid=project_pid,
            )
        # Same identity -> replay. Drop our staged copy; the in-flight run has
        # its own staged file.
        cleanup_staged(staged_paths)
        return ExistingDataPreparation(
            existing_run=existing, existing_snap=existing_snap
        )

    # ---- Phase 3+4: atomic project + snapshot + ownership gate --------
    # ``open_apply_atomic`` folds find_in_flight + create_snapshot + the run
    # INSERT into one repository transaction. A concurrent applier that already
    # owns this project returns was_opened=False with NO new snapshot written
    # (Codex M6 review #23 — race-losers must not persist snapshots they never
    # owned and consume config_version unboundedly).
    run_row, snapshot, was_opened = backend.open_apply_atomic(
        project_pid,
        config,
        intent_json={
            "source": "api",
            "identity_hash": request_identity,
            "force_refresh": force_refresh,
            **(extra_intent or {}),
        },
        kind=run_kind,
        scenario_id=None,
        created_by="api",
        code_version=code_version(),
        trace_context=trace_context,
    )
    if not was_opened:
        existing_identity = run_row.intent_json.get("identity_hash")
        if existing_identity != request_identity:
            _reject_conflict(
                staged_paths,
                in_flight_run_id=run_row.id,
                in_flight_identity=existing_identity,
                request_identity=request_identity,
                project_pid=project_pid,
            )
        cleanup_staged(staged_paths)
        return ExistingDataPreparation(existing_run=run_row, existing_snap=snapshot)

    return DataPreparationPlan(
        run_row=run_row,
        snapshot=snapshot,
        static_apply=static_apply,
        staged_paths=staged_paths,
        request_identity=request_identity,
    )


__all__ = [
    "DataPreparationPlan",
    "PreparedInputs",
    "prepare_data_preparation_inputs",
    "ExistingDataPreparation",
    "data_preparation_identity",
    "cleanup_staged",
    "prepare_data_preparation",
]
