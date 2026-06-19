"""System maintenance + cleanup service (the ``/api/v1/system`` workflow).

Module-level functions in the established service-layer style (mirrors
``apply_service`` / ``region_service`` / ``layers_service``): the route stays thin and
delegates here. This module owns the **filesystem** cleanups — the cross-project
download cache (``cache.dir``) and the scratch dir — plus the storage-usage walk. The
**DB-bearing** teardowns (``reset_project`` / ``delete_all_projects``) live on the
backend, which already owns per-project DB + artifact filesystem cleanup (see
``DuckdbBackend.delete_project``); ``factory_reset`` here composes the backend
``delete_all_projects`` with the cross-project fs clears (the full "factory reset").

Filesystem ops are meaningful only on a real (DuckDB) deployment. A test app with no
bound deployment has no ``deployment`` (the apply route reads ``getattr(app.state,
"deployment", None)``), so every fs function treats ``deployment is None`` as "no
roots": usage is zero and clears are no-ops rather than crashing.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.api.layer_registry import LAYER_REGISTRY
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.interfaces.backend import GlobalBackend, ProjectBackend


class StorageCategory(BaseModel):
    """One on-disk category in the storage-usage overview."""

    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    bytes: int


class StorageUsage(BaseModel):
    """Disk footprint per category — powers Settings → Maintenance "Storage"."""

    model_config = ConfigDict(extra="forbid")

    categories: list[StorageCategory]
    total_bytes: int


class ChoroplethCoverageIssue(BaseModel):
    """One choropleth layer's missing-value count."""

    model_config = ConfigDict(extra="forbid")

    type_slug: str
    attribute_key: str
    current_features: int
    features_missing_current_value: int


class CuratedIntegrityAudit(BaseModel):
    """Canonical dependent-row integrity report for one project backend."""

    model_config = ConfigDict(extra="forbid")

    current_observations_on_retired_features: int
    current_relationships_with_retired_endpoints: int
    choropleth_coverage: list[ChoroplethCoverageIssue]


def _dir_size(path: Path) -> int:
    """Total size in bytes of ``path`` (a file or directory tree). Missing
    paths and unreadable entries contribute 0 — sizing is best-effort and must
    never raise (it powers a GET). Symlinks are not followed (avoid double
    counting / escaping the tree)."""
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


def storage_usage(deployment: DeploymentConfig | None) -> StorageUsage:
    """Disk footprint of every disposable + canonical data category. Returns an
    empty/zero report when there is no deployment (a test app with no bound
    deployment)."""
    if deployment is None:
        return StorageUsage(categories=[], total_bytes=0)
    storage = deployment.storage
    data_dir = Path(storage.data_dir)
    specs: list[tuple[str, str, Path]] = [
        ("downloads", "Downloaded sources", Path(deployment.cache.dir)),
        ("artifacts", "Derived artifacts", data_dir / "artifacts"),
        ("project_dbs", "Project databases", Path(storage.project_db_dir)),
        ("global_db", "Global database", Path(storage.global_db_path)),
        ("scratch", "Temporary files", data_dir / "scratch"),
        ("uploads", "Uploaded files", data_dir / "uploads"),
    ]
    categories: list[StorageCategory] = []
    total = 0
    for key, label, path in specs:
        size = _dir_size(path)
        total += size
        categories.append(StorageCategory(key=key, label=label, bytes=size))
    return StorageUsage(categories=categories, total_bytes=total)


def _audit_duckdb_project(project_backend: Any) -> CuratedIntegrityAudit:
    con = project_backend._con  # noqa: SLF001 - project maintenance surface.
    obs_bad = con.execute(
        "SELECT COUNT(*) FROM curated.observation o "
        "LEFT JOIN curated.feature f ON f.id = o.feature_id "
        "WHERE o.is_current = TRUE AND (f.id IS NULL OR f.is_current = FALSE)"
    ).fetchone()[0]
    rel_bad = con.execute(
        "SELECT COUNT(*) FROM curated.feature_relationship r "
        "LEFT JOIN curated.feature p ON p.id = r.parent_feature_id "
        "LEFT JOIN curated.feature c ON c.id = r.child_feature_id "
        "WHERE r.is_current = TRUE AND r.scenario_id IS NULL "
        "AND (p.id IS NULL OR p.is_current = FALSE "
        "     OR c.id IS NULL OR c.is_current = FALSE)"
    ).fetchone()[0]
    coverage: list[ChoroplethCoverageIssue] = []
    for type_slug, style in LAYER_REGISTRY.items():
        attr = style.choropleth_attribute
        if attr is None:
            continue
        row = con.execute(
            "SELECT COUNT(*) AS n_features, "
            "       COUNT(o.id) AS n_with_value "
            "FROM curated.feature f "
            "LEFT JOIN curated.observation o "
            "  ON o.feature_id = f.id "
            " AND o.is_current = TRUE "
            " AND o.quality_flag != 'null' "
            " AND o.value_numeric IS NOT NULL "
            " AND o.attribute_key = ? "
            "WHERE f.is_current = TRUE AND f.type_slug = ?",
            [attr, type_slug],
        ).fetchone()
        current_features = int(row[0])
        missing = current_features - int(row[1])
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
        current_observations_on_retired_features=int(obs_bad),
        current_relationships_with_retired_endpoints=int(rel_bad),
        choropleth_coverage=coverage,
    )


def _audit_memory_project(project_backend: Any) -> CuratedIntegrityAudit:
    features = project_backend.feature._rows  # noqa: SLF001
    observations = project_backend.observation._rows  # noqa: SLF001
    relationships = project_backend.feature_relationship._rows  # noqa: SLF001

    def _current(fid: Any) -> bool:
        row = features.get(fid)
        return row is not None and bool(row.is_current)

    obs_bad = sum(
        1
        for row in observations.values()
        if row.is_current and not _current(row.feature_id)
    )
    rel_bad = sum(
        1
        for row in relationships.values()
        if row.is_current
        and row.scenario_id is None
        and not (_current(row.parent_feature_id) and _current(row.child_feature_id))
    )
    coverage: list[ChoroplethCoverageIssue] = []
    for type_slug, style in LAYER_REGISTRY.items():
        attr = style.choropleth_attribute
        if attr is None:
            continue
        current_feature_ids = {
            fid
            for fid, row in features.items()
            if row.is_current and row.type_slug == type_slug
        }
        if not current_feature_ids:
            continue
        with_value = {
            row.feature_id
            for row in observations.values()
            if row.is_current
            and row.attribute_key == attr
            and row.quality_flag != "null"
            and row.value_numeric is not None
            and row.feature_id in current_feature_ids
        }
        coverage.append(
            ChoroplethCoverageIssue(
                type_slug=type_slug,
                attribute_key=attr,
                current_features=len(current_feature_ids),
                features_missing_current_value=len(current_feature_ids - with_value),
            )
        )
    return CuratedIntegrityAudit(
        current_observations_on_retired_features=obs_bad,
        current_relationships_with_retired_endpoints=rel_bad,
        choropleth_coverage=coverage,
    )


def audit_curated_integrity(project_backend: ProjectBackend) -> CuratedIntegrityAudit:
    """Audit canonical dependent rows for one project backend."""
    if hasattr(project_backend, "_con"):
        return _audit_duckdb_project(project_backend)
    return _audit_memory_project(project_backend)


def repair_curated_integrity(project_backend: ProjectBackend) -> CuratedIntegrityAudit:
    """Retire invalid current dependent rows, then return a fresh audit.

    This intentionally does not guess-remap values. Projects with choropleth
    coverage issues should be rebuilt so loaders re-emit authoritative values.
    """
    project_backend.observation.retire_current_for_retired_features()
    project_backend.feature_relationship.retire_current_for_retired_features()
    return audit_curated_integrity(project_backend)


def _clear_dir_contents(root: Path) -> None:
    """Remove every child of ``root`` (files + subtrees), then leave ``root``
    existing but empty. ``ignore_errors`` / swallowed ``OSError`` mirror
    ``delete_project``'s teardown — a locked or already-gone child must not
    abort the sweep (the clears are idempotent, safe to re-run)."""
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


def clear_downloads(deployment: DeploymentConfig | None) -> None:
    """Empty the cross-project Tier-1 download cache (``cache.dir`` — OSM
    extracts, population rasters, GTFS, geocoding). Fail-open by design: the
    next apply re-downloads. This is the bust for a stale/partial cached
    population clip. No-op without a deployment."""
    if deployment is None:
        return
    _clear_dir_contents(Path(deployment.cache.dir))


def clear_scratch(deployment: DeploymentConfig | None) -> None:
    """Empty ``<data_dir>/scratch`` (orphaned per-run staging dirs + worker
    logs). No canonical data lives here. No-op without a deployment."""
    if deployment is None:
        return
    _clear_dir_contents(Path(deployment.storage.data_dir) / "scratch")


def factory_reset(backend: GlobalBackend, deployment: DeploymentConfig | None) -> None:
    """Return the system to first-run state: delete every project (DB tiers +
    per-project dirs, via ``backend.delete_all_projects``) THEN clear the
    cross-project download cache + scratch. ``delete_all_projects`` raises
    ``ProjectInUseError`` (→ 409) if any run is in flight, so the fs clears only
    run once the DB wipe is known safe. Idempotent — safe to re-run."""
    backend.delete_all_projects()
    clear_downloads(deployment)
    clear_scratch(deployment)
