"""Prepare data-preparation inputs — validation, staging and identity.

``prepare_data_preparation_inputs`` is the pre-execution unit the workflow's
data-preparation thunk runs: canonicalize + stage the declared sources, fold
the config hash with the staged content fingerprint into the apply identity,
and enforce codename/name immutability. The phase run the workflow planned is
the execution record; nothing here opens one.

(The legacy route half — in-flight arbitration over the DuckDB run ledger and
``open_apply_atomic`` — was deleted with POST /data-preparation/run.)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ghsci._hashing import tagged_digest
from ghsci.catalog.resolution import hash_project_config
from ghsci.orchestration.resolver import (
    StaticApplyConfigResult,
    UnresolvableConfigError,
    validate_static_apply_config,
)
from ghsci.settings.project_config import ProjectConfig
from ghsci.storage.ids import ProjectId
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
                "new project.",
                context={"error_code": "project_identity_changed"},
            )
    except UnknownProjectError:
        # Brand-new project — the caller's open path will insert it.
        pass

    return PreparedInputs(
        static_apply=static_apply,
        staged_paths=staged_paths,
        request_identity=request_identity,
    )


__all__ = [
    "PreparedInputs",
    "cleanup_staged",
    "data_preparation_identity",
    "prepare_data_preparation_inputs",
]
