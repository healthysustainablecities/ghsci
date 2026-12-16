"""System maintenance + cleanup service (the ``/api/v1/system`` workflow).

Module-level functions in the established service-layer style (mirrors
``region_service`` / ``layers_service``): routes stay thin and
delegate here. This module owns the **filesystem** side of reset — an operation-aware
**reset manifest** built from ``DeploymentConfig``, path-safety validation, and strict
cleanup — plus the storage-usage walk and the curated-integrity audit/repair. The
DB-bearing global purge lives on the backend (``GlobalBackend.purge_global_state``);
the online factory reset is orchestrated by the *route* (which owns the maintenance
lease + phased DB-gate release) — these functions take **no** async locks.

Two meanings of "reset" stay separate: the **online** factory reset clears directory
*contents* (roots preserved) and logically purges the global DB (file retained); the
**offline** physical reset (``scripts/reset_data.py``) *removes* the files themselves,
global DB included, while the API + workers are stopped.

Filesystem ops are meaningful only on a real (DuckDB) deployment. A test app with no
bound deployment has no ``deployment``; every function treats ``deployment is None`` as
"no roots".
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ghsci.api.errors import MaintenanceCleanupError, MaintenanceSafetyError
from ghsci.api.layers_service import choropleth_values
from ghsci.loaders.pins import dataset_name
from ghsci.settings.deployment import DeploymentConfig
from ghsci.spatial.layer_registry import LAYER_REGISTRY
from ghsci.spatial.snapshots import published_result_sets, result_name
from ghsci.storage.grid_layers import LayerProblem
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend, ProjectBackend
from ghsci.storage.interfaces.cache_catalog import CacheCatalogRepository
from ghsci.storage.sqlite.backend import SqliteControlPlane, default_control_db_path
from ghsci.uploads import user_uploads_root
from ghsci.workflow.registry import build_default_registry

_log = logging.getLogger("ghsci.api.maintenance")

CleanupAction = Literal[
    "individual_clear",  # a dedicated best-effort button (downloads, scratch)
    "project_reset",
    "project_delete",
    "factory_reset",
    "offline_reset",
]
OnlineAction = Literal["none", "clear_contents", "logical_purge"]
OfflineAction = Literal["none", "remove"]

# Known DuckDB single-file companions to remove in an OFFLINE reset (server stopped).
# Verified against the pinned DuckDB (1.5.x): a clean close checkpoints away the WAL,
# so ``<db>.wal`` (file) / ``<db>.tmp`` (spill dir) linger only after a crash. Enumerated
# exactly — never globbed. Re-verify if the pinned DuckDB major version changes.
_GLOBAL_DB_COMPANIONS: tuple[tuple[str, Literal["file", "directory"]], ...] = (
    (".wal", "file"),
    (".tmp", "directory"),
)

# SQLite WAL mode may leave either sidecar after a crash. They belong to the same
# control database generation and must be removed with it during a clean-start reset;
# retaining either while replacing the main file is not a supported recovery path.
_CONTROL_DB_COMPANIONS: tuple[str, ...] = ("-wal", "-shm")

_CATEGORY_LABELS: dict[str, str] = {
    "downloads": "Downloaded sources",
    "scratch": "Temporary files",
    "staging": "Upload staging",
    "artifacts": "Project files",
    "project_dbs": "Project databases",
    "uploads": "Uploaded files",
    "lineage": "Lineage logs",
    "global_db": "Global database",
    "control_db": "Workflow control database",
}


@dataclass(frozen=True)
class ResetTarget:
    """One reset target: where it is, and what each reset operation does to it."""

    key: str
    path: Path
    target_kind: Literal["file", "directory"]
    online_action: OnlineAction
    offline_action: OfflineAction
    cleanup_actions: frozenset[CleanupAction]


class StorageCategory(BaseModel):
    """One on-disk category in the storage-usage overview."""

    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    bytes: int
    cleanup_actions: list[CleanupAction]
    factory_reset_effect: OnlineAction
    """What an online factory reset does: ``clear_contents`` (dirs),
    ``logical_purge`` (the global DB — emptied, file retained), or ``none``."""
    offline_reset_effect: OfflineAction
    """What the offline physical reset does: ``remove`` or ``none``."""


class StorageUsage(BaseModel):
    """Disk footprint per category — powers Admin › System "Storage"."""

    model_config = ConfigDict(extra="forbid")

    categories: list[StorageCategory]
    total_bytes: int | None
    """``None`` when configured roots overlap (a sum would double-count); see
    ``warnings``."""
    warnings: list[str] = []


class PinnedProject(BaseModel):
    """A project holding sources that the provider replaces in place, so that
    once Clear downloads removes its copy, nothing can fetch the same bytes."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    name: str
    datasets: list[str]
    """What each is called to the user (as in ``SourcePinUnavailable``)."""


def pinned_projects(catalog: CacheCatalogRepository) -> list[PinnedProject]:
    """Projects with a source replaced in place upstream, for the Clear
    downloads warning: what they would lose if the cached copy is cleared and
    the provider has since replaced the file."""
    grouped: dict[str, PinnedProject] = {}
    for pin, name in catalog.list_replaced_in_place_pins():
        project = grouped.setdefault(
            pin.project_id,
            PinnedProject(project_id=pin.project_id, name=name, datasets=[]),
        )
        label = dataset_name(pin.loader_role, pin.source_part)
        if label not in project.datasets:
            project.datasets.append(label)
    return list(grouped.values())


class ChoroplethCoverageIssue(BaseModel):
    """One choropleth layer's missing-value count."""

    model_config = ConfigDict(extra="forbid")

    type_slug: str
    attribute_key: str
    current_features: int
    features_missing_current_value: int


class UnreadableGridLayer(BaseModel):
    """A layer of the grid whose values cannot be read (ADR 0028, decision 12)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    """An input's key, or a result's indicator and travel mode."""
    problem: LayerProblem
    """Repair removes a ``damaged`` file; the next run makes every one again."""


class CuratedIntegrityAudit(BaseModel):
    """What a project's stored data lacks: dependent rows of retired features, values
    of current ones, and files of the grid's layers."""

    model_config = ConfigDict(extra="forbid")

    current_observations_on_retired_features: int
    current_relationships_with_retired_endpoints: int
    choropleth_coverage: list[ChoroplethCoverageIssue]
    unreadable_grid_layers: list[UnreadableGridLayer]


# ---- Reset manifest -------------------------------------------------


def build_reset_manifest(
    deployment: DeploymentConfig,
    *,
    operation: Literal["factory_reset", "offline_reset"],
) -> list[ResetTarget]:
    """Enumerate the reset targets for ``operation`` from ``DeploymentConfig``.

    Every destructive root is named explicitly (no "other configured roots"). The
    online set clears directory contents (roots kept) and marks the global DB
    ``logical_purge`` (emptied by ``purge_global_state``, file retained). The offline
    set additionally removes the global DB *file* and its verified companions. Uploads
    are included only when ``uploads_dir`` is configured (the GHSCI-owned sandbox — no
    ``data_dir/uploads`` fallback); lineage only when file-based.
    """
    storage = deployment.storage
    data_dir = Path(storage.data_dir)
    targets: list[ResetTarget] = []

    def add(
        key: str,
        path: Path | str,
        kind: Literal["file", "directory"],
        online: OnlineAction,
        offline: OfflineAction,
        actions: set[CleanupAction],
    ) -> None:
        targets.append(
            ResetTarget(key, Path(path), kind, online, offline, frozenset(actions))
        )

    def add_dir(key: str, path: Path | str, actions: set[CleanupAction]) -> None:
        # Every directory target is emptied online and removed offline.
        add(key, path, "directory", "clear_contents", "remove", actions)

    add_dir(
        "downloads",
        deployment.cache.dir,
        {"individual_clear", "factory_reset", "offline_reset"},
    )
    add_dir(
        "scratch",
        data_dir / "scratch",
        {"individual_clear", "factory_reset", "offline_reset"},
    )
    add_dir("staging", data_dir / "staging", {"factory_reset", "offline_reset"})
    add_dir(
        "artifacts",
        data_dir / "artifacts",
        {"project_reset", "project_delete", "factory_reset", "offline_reset"},
    )
    add_dir(
        "project_dbs",
        storage.project_db_dir,
        {"project_reset", "project_delete", "factory_reset", "offline_reset"},
    )
    if storage.uploads_dir is not None:
        add_dir("uploads", storage.uploads_dir, {"factory_reset", "offline_reset"})
    if deployment.lineage.transport == "file" and deployment.lineage.file_path:
        add_dir(
            "lineage", deployment.lineage.file_path, {"factory_reset", "offline_reset"}
        )
    # The global DB: logically purged online (rows gone, file + schema retained),
    # physically removed offline.
    add(
        "global_db",
        storage.global_db_path,
        "file",
        "logical_purge",
        "remove",
        {"factory_reset", "offline_reset"},
    )
    # The SQLite control plane is a separate physical database derived from the
    # storage root. Online reset does not physically remove database files; the
    # offline clean-start operation must remove this one so rewritten
    # pre-deployment baselines cannot collide with an older ledger.
    control_db = default_control_db_path(deployment)
    add(
        "control_db",
        control_db,
        "file",
        "none",
        "remove",
        {"offline_reset"},
    )
    if operation == "offline_reset":
        for suffix, kind in _GLOBAL_DB_COMPANIONS:
            add(
                f"global_db_companion{suffix}",
                Path(f"{storage.global_db_path}{suffix}"),
                kind,
                "none",
                "remove",
                {"offline_reset"},
            )
        for suffix in _CONTROL_DB_COMPANIONS:
            add(
                f"control_db_companion{suffix}",
                Path(f"{control_db}{suffix}"),
                "file",
                "none",
                "remove",
                {"offline_reset"},
            )
    return targets


def remove_user_uploads_root(deployment: DeploymentConfig, owner_id: str) -> list[str]:
    """Delete exactly ``<uploads_root>/u/<uuid>``. Returns problems, never raises.

    Every guard here exists because the failure mode is deleting somebody
    else's files, or everybody's:

    * ``uploads_dir is None`` → nothing to remove. ``user_uploads_root(None, …)``
      raises rather than guessing, so this is checked first.
    * **A falsy ``owner_id`` is a hard refusal.** ``user_uploads_root(dir, None)``
      returns the FLAT root — the shared pre-cutover directory holding every
      user's files. A None slipping through would delete all of them.
    * The id must parse as a UUID, so a traversal fragment cannot become a
      path component.
    * Canonical containment is PROVEN after resolution, not assumed from
      construction, because a symlink can move a resolved path elsewhere.

    ``validate_reset_manifest`` is deliberately NOT reused: it validates the
    deployment's configured ROOTS by key, and this is a per-user subdirectory
    of one of them. Its primitives are — ``_protected_anchors`` and
    ``_strict_remove`` — plus the containment check neither makes, since
    ``_protected_anchors`` does not include ``uploads_dir``.
    """

    if not owner_id:
        # Not a guard against a typo — against the flat root.
        return ["refused: remove_user_uploads_root requires an owner id"]
    try:
        UUID(owner_id)
    except ValueError:
        return [f"refused: owner id {owner_id!r} is not a UUID"]
    uploads_dir = deployment.storage.uploads_dir
    if uploads_dir is None:
        return []

    uploads_root = Path(uploads_dir).resolve()
    target = user_uploads_root(uploads_dir, owner_id)
    if not target.exists():
        return []
    if target.is_symlink():
        # Removing the link would be right; following it would delete whatever
        # it points at. Refuse and let an operator look.
        return [f"refused: {target} is a symlink"]
    resolved = target.resolve()
    # Containment PROVEN after resolution: construction says nothing about
    # where a symlinked component actually lands.
    if resolved == uploads_root or not _is_ancestor(uploads_root, resolved):
        return [f"refused: {resolved} is not inside the uploads root"]
    if resolved in _protected_anchors(deployment):
        return [f"refused: {resolved} is a protected anchor"]
    return _strict_remove(resolved)


def _is_ancestor(a: Path, b: Path) -> bool:
    """True if ``a`` is a strict ancestor of ``b`` (``b`` lives under ``a``)."""
    return a != b and b.is_relative_to(a)


def _protected_anchors(deployment: DeploymentConfig) -> set[Path]:
    return {
        Path.home().resolve(strict=False),
        Path.cwd().resolve(strict=False),
        Path(deployment.storage.data_dir).resolve(strict=False),
    }


def validate_reset_manifest(
    targets: list[ResetTarget], deployment: DeploymentConfig
) -> list[tuple[ResetTarget, Path]]:
    """Validate every target BEFORE any mutation and return ``(target, resolved)``.

    Raises ``MaintenanceSafetyError`` (carrying only safe category keys) if a target's
    root is a symlink, resolves to a protected anchor (``/``, home, cwd, ``data_dir``
    itself), two different keys resolve to the same path (configuration collision — not
    silently deduped), or two targets unexpectedly overlap. External configured roots
    (uploads, lineage) are allowed; ownership is never inferred from being under
    ``data_dir``.
    """
    unsafe: set[str] = set()
    protected = _protected_anchors(deployment)
    seen: dict[Path, str] = {}
    resolved_targets: list[tuple[ResetTarget, Path]] = []

    for target in targets:
        raw = target.path
        try:
            if raw.is_symlink():  # checked BEFORE resolving
                unsafe.add(target.key)
                _log.warning("reset target %r root is a symlink: %s", target.key, raw)
                continue
        except OSError:
            unsafe.add(target.key)
            continue
        resolved = raw.resolve(strict=False)
        if resolved == Path(resolved.anchor) or resolved in protected:
            unsafe.add(target.key)
            _log.warning("reset target %r resolves to a protected anchor", target.key)
            continue
        prior = seen.get(resolved)
        if prior is not None:
            if prior != target.key:  # collision across category keys
                unsafe.update({prior, target.key})
                _log.warning(
                    "reset targets %r and %r resolve to the same path",
                    prior,
                    target.key,
                )
            continue  # identical (key, path) → dedupe
        seen[resolved] = target.key
        resolved_targets.append((target, resolved))

    for i, (t1, p1) in enumerate(resolved_targets):
        for t2, p2 in resolved_targets[i + 1 :]:
            if _is_ancestor(p1, p2) or _is_ancestor(p2, p1):
                unsafe.update({t1.key, t2.key})
                _log.warning("reset targets %r and %r overlap", t1.key, t2.key)

    if unsafe:
        raise MaintenanceSafetyError(sorted(unsafe))
    return resolved_targets


# ---- Strict cleanup -------------------------------------------------


def _strict_clear_dir(resolved: Path) -> list[str]:
    """Clear a directory's CONTENTS (root preserved). Returns the child paths that
    failed. Missing root ⇒ already empty. Never follows symlinks: child symlinks are
    unlinked, real subtrees ``rmtree``'d (which itself unlinks nested symlinks)."""
    failures: list[str] = []
    if not resolved.exists():
        return failures
    if resolved.is_symlink():  # validated away, but never traverse a symlinked root
        return [str(resolved)]
    for child in resolved.iterdir():
        try:
            if child.is_symlink():
                child.unlink()
            elif child.is_dir():
                shutil.rmtree(child)  # strict: no ignore_errors
            else:
                child.unlink()
        except OSError as exc:
            _log.warning("strict clear failed for %s: %s", child, exc)
            failures.append(str(child))
    try:
        if any(resolved.iterdir()) and not failures:
            failures.append(str(resolved))
    except OSError:
        failures.append(str(resolved))
    return failures


def _strict_remove(resolved: Path) -> list[str]:
    """Physically remove a target (offline). Returns failures. Missing ⇒ done.
    Never follows symlinks."""
    failures: list[str] = []
    try:
        if resolved.is_symlink():
            resolved.unlink()
        elif not resolved.exists():
            return failures
        elif resolved.is_dir():
            shutil.rmtree(resolved)
        else:
            resolved.unlink()
    except OSError as exc:
        _log.warning("strict remove failed for %s: %s", resolved, exc)
        failures.append(str(resolved))
    if resolved.exists() or resolved.is_symlink():
        failures.append(str(resolved))
    return failures


def clear_online_filesystem_targets(
    resolved_targets: list[tuple[ResetTarget, Path]],
) -> None:
    """Strictly clear the CONTENTS of every online ``clear_contents`` target (the
    global DB's ``logical_purge`` is handled by the backend, not here). Raises
    ``MaintenanceCleanupError`` (safe category keys) if any target isn't fully cleared —
    so the route never returns success with residual data."""
    failed: list[str] = []
    for target, resolved in resolved_targets:
        if target.online_action != "clear_contents":
            continue
        if _strict_clear_dir(resolved):
            failed.append(target.key)
    if failed:
        raise MaintenanceCleanupError(sorted(set(failed)))


def remove_offline_targets(
    resolved_targets: list[tuple[ResetTarget, Path]],
) -> list[str]:
    """Physically remove every offline ``remove`` target. Returns the failed category
    keys (the offline script decides the exit code) — this function does not raise so
    the script can report every failure at once."""
    failed: list[str] = []
    for target, resolved in resolved_targets:
        if target.offline_action != "remove":
            continue
        if _strict_remove(resolved):
            failed.append(target.key)
    return failed


# ---- Storage usage --------------------------------------------------


def dir_size(path: Path) -> int:
    """Total size in bytes of ``path`` (a file or directory tree). Missing paths and
    unreadable entries contribute 0 — sizing is best-effort and must never raise (it
    powers a GET). Symlinks are not followed (avoid double counting / escaping).

    One measure for every size the app shows or enforces: ``storage_usage``
    below, the administration console's per-account sweep in
    ``api.admin_usage``, an account's own usage, and the upload quota, which
    must count what the console shows."""
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for child in path.rglob("*"):
        try:
            if child.is_file() and not child.is_symlink():
                total += child.stat().st_size
        except OSError:
            continue
    return total


def overlapping_roots(labelled: list[tuple[str, Path]]) -> list[tuple[str, str]]:
    """Which of these roots contain one another, as label pairs.

    Extracted so the deployment-wide report and the per-account sweep share ONE
    rule: overlapping roots make any sum a double-count, and two surfaces
    disagreeing about whether that has happened is worse than either answer.

    Returns the pairs rather than a bool because ``storage_usage`` names them in
    its warnings, and a caller that only needs the yes/no can take ``bool(...)``.
    """

    collisions: list[tuple[str, str]] = []
    for index, (label_a, path_a) in enumerate(labelled):
        for label_b, path_b in labelled[index + 1 :]:
            if (
                path_a == path_b
                or _is_ancestor(path_a, path_b)
                or _is_ancestor(path_b, path_a)
            ):
                collisions.append((label_a, label_b))
    return collisions


def storage_usage(deployment: DeploymentConfig | None) -> StorageUsage:
    """Disk footprint of every reset category. READ-ONLY: it never raises the
    destructive-safety error — overlapping configured roots are reported as a warning
    with ``total_bytes=None`` (a sum would double-count) instead. Empty when there is no
    bound deployment."""
    if deployment is None:
        return StorageUsage(categories=[], total_bytes=0, warnings=[])
    targets = build_reset_manifest(deployment, operation="factory_reset")

    categories: list[StorageCategory] = []
    resolved: list[tuple[str, Path]] = []
    for target in targets:
        categories.append(
            StorageCategory(
                key=target.key,
                label=_CATEGORY_LABELS.get(target.key, target.key),
                bytes=dir_size(target.path),
                cleanup_actions=sorted(target.cleanup_actions),
                factory_reset_effect=target.online_action,
                offline_reset_effect=target.offline_action,
            )
        )
        resolved.append((target.key, target.path.resolve(strict=False)))

    collisions = overlapping_roots(resolved)
    warnings = [f"configured storage paths overlap: {a} and {b}" for a, b in collisions]
    total = None if collisions else sum(c.bytes for c in categories)
    return StorageUsage(categories=categories, total_bytes=total, warnings=warnings)


# ---- Curated integrity ----------------------------------------------


def _unreadable_layers(
    project_backend: ProjectBackend,
) -> list[tuple[str, str, LayerProblem]]:
    """(name, digest, problem) of every input and current result of the grid that
    cannot be read."""
    layers = project_backend.grid_layers
    named = [
        (key, row.digest, row.grid_digest)
        for key in layers.keys()
        if (row := layers.input(key)) is not None
    ] + [
        (result_name(s.indicator_slug, s.network_mode), digest, s.grid_digest)
        for s in published_result_sets(project_backend)
        if (digest := s.grid_layer_digest) is not None
    ]
    return [
        (name, digest, problem)
        for name, digest, grid in named
        if (problem := layers.problem(digest, grid)) is not None
    ]


def audit_curated_integrity(project_backend: ProjectBackend) -> CuratedIntegrityAudit:
    """Audit one project's stored rows and grid layers; every layer is opened."""
    coverage: list[ChoroplethCoverageIssue] = []
    for type_slug, style in LAYER_REGISTRY.items():
        attr = style.choropleth_attribute
        if attr is None:
            continue
        current_features = len(
            project_backend.feature.list_current_feature_ids(
                feature_type_slug=type_slug
            )
        )
        missing = current_features - len(
            choropleth_values(project_backend, style) or {}
        )
        if current_features:
            coverage.append(
                ChoroplethCoverageIssue(
                    type_slug=type_slug,
                    attribute_key=attr,
                    current_features=current_features,
                    features_missing_current_value=missing,
                )
            )
    return CuratedIntegrityAudit(
        current_observations_on_retired_features=(
            project_backend.observation.count_current_for_retired_features()
        ),
        current_relationships_with_retired_endpoints=(
            project_backend.feature_relationship.count_current_for_retired_features()
        ),
        choropleth_coverage=coverage,
        unreadable_grid_layers=[
            UnreadableGridLayer(name=name, problem=problem)
            for name, _, problem in _unreadable_layers(project_backend)
        ],
    )


def repair_curated_integrity(project_backend: ProjectBackend) -> CuratedIntegrityAudit:
    """Retire invalid current dependent rows and remove the damaged files of grid
    layers, then return a fresh audit.

    This intentionally does not guess-remap values. Projects with choropleth
    coverage issues should be rebuilt so loaders re-emit authoritative values.
    """
    for _, digest, problem in _unreadable_layers(project_backend):
        if problem == "damaged":
            project_backend.grid_layers.remove(digest)
    project_backend.observation.retire_current_for_retired_features()
    project_backend.feature_relationship.retire_current_for_retired_features()
    return audit_curated_integrity(project_backend)


def reset_project_data(
    backend: GlobalBackend, plane: SqliteControlPlane, project_id: ProjectId
) -> None:
    """Wipe one project's data, keep its config, and stop serving the wiped phases.

    The one reset both ``POST /projects/{id}/reset`` and the built-in example
    drift reconcile run. The backend wipe is only half of it: without the
    invalidation the current publications still point at data that is gone,
    and Analysis reads those phases as current. The invalidation runs only
    after the wipe succeeds, so a refused wipe (``ProjectInUseError``) keeps
    serving data that is still there. An unknown project is
    ``UnknownProjectError`` (404), read from the plane (spec D5).
    """
    plane.project_config.get_project(project_id)
    backend.reset_project(project_id)
    invalidate_from(
        plane,
        str(project_id),
        "data_preparation",
        now=datetime.now(UTC),
        reason="project_reset",
    )


def invalidate_from(
    plane: SqliteControlPlane,
    project_id: str,
    phase_key: str,
    *,
    now: datetime,
    reason: str,
) -> None:
    """Stop serving ``phase_key`` and every phase built on it.

    The phase graph decides what is built on what, as it does when a run
    publishes; a wipe that stopped at a hard-coded list left the report phase
    current over PDFs that were gone.
    """
    for key in (phase_key, *build_default_registry().descendants(phase_key)):
        plane.phase_output.invalidate_current(
            project_id, "", key, now=now, reason=reason
        )


def clear_indicator_results(
    backend: GlobalBackend, plane: SqliteControlPlane, ids: list[ProjectId] | None
) -> int:
    """Delete the indicator results of the projects ``ids`` (every project for
    ``None``), and the grid layers and map records that held them, keeping their
    features and config. Returns the result-set count removed.

    The projection must not keep promising results the storage no longer holds:
    the indicator phase and every phase built on it go stale first, so the next
    workflow recomputes them. Caller owns admission (the not-busy check). An
    unknown project in ``ids`` is ``UnknownProjectError`` (404).
    """
    now = datetime.now(UTC)
    if ids is None:
        targets = [project.id for project in plane.project_config.list_projects()]
    else:
        targets = [plane.project_config.get_project(pid).id for pid in ids]
    for pid in targets:
        invalidate_from(
            plane,
            str(pid),
            "indicator_computation",
            now=now,
            reason="results_deleted",
        )
    removed = 0
    for pid in targets:
        removed += backend.delete_indicator_results(pid)
        lifecycle = backend.project_lifecycle
        # Also with no result left to delete: an earlier clear may have kept the files.
        # A project that never ran has no folder, and is not opened.
        if lifecycle is None or not lifecycle.artifacts_dir(pid).is_dir():
            continue
        try:
            _prune_layers(
                backend.open_project_backend(pid),
                lifecycle.artifacts_dir(pid),
                dry_run=False,
            )
        except Exception:  # noqa: BLE001 - the other projects are still to clear
            _log.exception("files of the cleared results of %s not removed", pid)
    return removed


# ---- Per-project disk reclaim (retention + tiles) ---------------------------


def _prune_layers(
    project_backend: ProjectBackend, artifacts: Path, *, dry_run: bool
) -> int:
    """Remove the map's superseded records and links, then the grid files nothing
    names any more; the bytes the first freed."""
    from ghsci.orchestration.rasters import (
        current_raster_keys,
        prune_rasters,
        recorded_layers,
    )

    freed = prune_rasters(
        artifacts, current_raster_keys(project_backend), dry_run=dry_run
    )
    if not dry_run:
        try:
            project_backend.grid_layers.prune(recorded_layers(artifacts))
        except Exception:  # noqa: BLE001 - the rest is still worth reclaiming
            _log.exception("superseded grid layers not removed")
    return freed


class ProjectReclaimReport(BaseModel):
    """What the reclaim removed (or, dry run, would remove) for one project."""

    model_config = ConfigDict(extra="forbid")

    dry_run: bool
    superseded_sets_deleted: int
    superseded_rows_deleted: int
    ephemeral_rows_deleted: int
    ephemeral_sets_stamped: int
    orphan_generations_deleted: int
    tile_generations_pruned: int
    tile_bytes_pruned: int
    raster_bytes_pruned: int
    db_bytes_before: int
    db_bytes_after: int


def reclaim_project_space(
    backend: Any,
    plane: SqliteControlPlane,
    project_id: UUID,
    *,
    dry_run: bool = True,
) -> ProjectReclaimReport:
    """Retention prune + stale tile generations + superseded value rasters and grid
    layers (the report does not count the last).

    The measured shape this addresses: 53–67 % of result rows in superseded
    sets, most of the rest pre-#341 sample-grain intermediates, and every tile
    generation ever built still on disk. Since the post-publish retention hook
    (``Orchestrator._prune_superseded_results``) new runs prune their own
    history, so this endpoint's remaining jobs are the ones automation cannot
    do in-run: compaction (returning freed pages to the filesystem), tile
    generations of projects that stopped rebuilding, and pre-hook debt. Caller
    owns admission (the exclusive maintenance lease + not-busy check); this
    function owns only the work.

    Tile pruning needs the current serving generation; when the project has no
    resolvable one (never applied) tiles are left alone —
    refusing to guess beats deleting the wrong directory. Compaction is the
    caller's (``GlobalBackend.compact_project_storage``, outside the DB gate), so
    the report's ``db_bytes_*`` are 0 here.
    """
    from ghsci.api.map_generation import resolve_current_map_generation
    from ghsci.indicators._ephemeral import ephemeral_slugs_to_grain
    from ghsci.spatial.pmtiles import prune_tile_generations

    pid = ProjectId(project_id)
    project_backend = backend.open_project_backend(pid)
    retention = project_backend.indicator_result.prune_result_history(
        ephemeral_slugs_to_grain=ephemeral_slugs_to_grain(), dry_run=dry_run
    )

    artifacts = backend.project_lifecycle.artifacts_dir(pid)
    raster_bytes = _prune_layers(project_backend, artifacts, dry_run=dry_run)

    tile_dirs = 0
    tile_bytes = 0
    try:
        generation = resolve_current_map_generation(plane, pid)
    except Exception:  # noqa: BLE001 — no current output = nothing to prune
        generation = None
    if generation is not None:
        tile_dirs, tile_bytes = prune_tile_generations(
            artifacts / "tiles",
            current=generation.data_generation,
            dry_run=dry_run,
        )

    return ProjectReclaimReport(
        dry_run=dry_run,
        superseded_sets_deleted=retention.superseded_sets_deleted,
        superseded_rows_deleted=retention.superseded_rows_deleted,
        ephemeral_rows_deleted=retention.ephemeral_rows_deleted,
        ephemeral_sets_stamped=retention.ephemeral_sets_stamped,
        orphan_generations_deleted=retention.orphan_generations_deleted,
        tile_generations_pruned=tile_dirs,
        tile_bytes_pruned=tile_bytes,
        raster_bytes_pruned=raster_bytes,
        db_bytes_before=0,
        db_bytes_after=0,
    )


# ---- Best-effort individual clears (Maintenance "Reclaim space" buttons) ----


def _clear_dir_contents(root: Path) -> None:
    """Remove every child of ``root`` (files + subtrees), then leave ``root`` existing
    but empty. Best-effort (``ignore_errors`` / swallowed ``OSError``) — for the
    individual low-risk cleanup buttons only; factory/offline reset use the strict
    variants above. Idempotent."""
    if root.exists():
        for child in root.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink()
                except OSError:
                    pass
    root.mkdir(parents=True, exist_ok=True)


def clear_downloads(
    deployment: DeploymentConfig | None,
    *,
    catalog: CacheCatalogRepository,
) -> None:
    """Empty the cross-project Tier-1 download cache (``cache.dir`` — OSM extracts,
    population rasters, GTFS, geocoding, and the managed osmnx cache). Fail-open: the
    next apply re-downloads. No-op without a deployment."""
    if deployment is None:
        return
    cache_root = Path(deployment.cache.dir)
    _clear_dir_contents(cache_root)
    # Keep the control plane's catalog consistent with the filesystem mutation.
    # Without this, ordinary reruns would retain stale source selections after
    # the operator explicitly asked to clear downloaded inputs.
    catalog.forget_payloads_under(str(cache_root.resolve()))


def clear_scratch(deployment: DeploymentConfig | None) -> None:
    """Empty ``<data_dir>/scratch`` (orphaned per-run staging dirs + worker logs). No
    canonical data lives here. No-op without a deployment."""
    if deployment is None:
        return
    _clear_dir_contents(Path(deployment.storage.data_dir) / "scratch")
