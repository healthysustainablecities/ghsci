"""Tier 2 — ``api.maintenance_service`` filesystem ops + storage sizing.

Pure-filesystem behaviour: the storage-usage walk, the cross-project download
cache + scratch clears, and the ``deployment is None`` no-op guard (a test app
with no bound deployment has no on-disk roots).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest

from ghsci.api import maintenance_service as svc
from ghsci.api.errors import MaintenanceSafetyError
from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.duckdb_backend import duckdb_backend
from tests._support.grid import write_grid, write_layer


def _deployment(tmp_path: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
                # uploads_dir is the GHSCI-owned sandbox — reported/wiped only when set.
                "uploads_dir": str(tmp_path / "uploads"),
            },
            # Pin the lineage dir under tmp so the storage walk stays deterministic
            # (the default follows ``storage.data_dir``).
            "lineage": {"transport": "file", "file_path": str(tmp_path / "logs")},
        }
    )


def _write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


@pytest.fixture
def seeded(tmp_path: Path) -> DeploymentConfig:
    """A deployment whose data tree has one file in each category."""
    deployment = _deployment(tmp_path)
    _write(Path(deployment.cache.dir) / "osm" / "extract.bin", 100)
    _write(tmp_path / "artifacts" / "pid" / "graph.bin", 40)
    _write(Path(deployment.storage.project_db_dir) / "pid" / "project.duckdb", 30)
    _write(Path(deployment.storage.global_db_path), 20)
    _write(tmp_path / "scratch" / "run1" / "worker.log", 50)
    _write(tmp_path / "uploads" / "pop.tif", 10)
    return deployment


@pytest.mark.unit
def test_storage_usage_sums_each_category(seeded: DeploymentConfig) -> None:
    usage = svc.storage_usage(seeded)
    by_key = {c.key: c.bytes for c in usage.categories}
    assert by_key == {
        "downloads": 100,
        "artifacts": 40,
        "project_dbs": 30,
        "global_db": 20,
        "control_db": 0,
        "scratch": 50,
        "uploads": 10,
        "staging": 0,
        "lineage": 0,
    }
    assert usage.total_bytes == 250
    assert usage.warnings == []
    # Effects are per-category: the global DB is logically purged online (file kept),
    # every managed dir is content-cleared, and everything is removed offline.
    by_cat = {c.key: c for c in usage.categories}
    assert by_cat["global_db"].factory_reset_effect == "logical_purge"
    assert by_cat["global_db"].offline_reset_effect == "remove"
    assert by_cat["downloads"].factory_reset_effect == "clear_contents"
    assert "individual_clear" in by_cat["downloads"].cleanup_actions


@pytest.mark.unit
def test_clear_downloads_empties_only_the_cache(seeded: DeploymentConfig) -> None:
    svc.clear_downloads(seeded, catalog=Mock())
    cache_dir = Path(seeded.cache.dir)
    assert cache_dir.exists()  # root preserved, contents gone
    assert list(cache_dir.iterdir()) == []
    # Other categories untouched.
    usage = {c.key: c.bytes for c in svc.storage_usage(seeded).categories}
    assert usage["downloads"] == 0
    assert usage["project_dbs"] == 30
    assert usage["scratch"] == 50


@pytest.mark.unit
def test_clear_scratch_empties_only_scratch(seeded: DeploymentConfig) -> None:
    svc.clear_scratch(seeded)
    scratch = Path(seeded.storage.data_dir) / "scratch"
    assert scratch.exists()
    assert list(scratch.iterdir()) == []
    usage = {c.key: c.bytes for c in svc.storage_usage(seeded).categories}
    assert usage["scratch"] == 0
    assert usage["downloads"] == 100  # untouched


@pytest.mark.unit
def test_none_deployment_is_a_safe_noop() -> None:
    # A test app with no bound deployment: no deployment, no filesystem roots.
    usage = svc.storage_usage(None)
    assert usage.categories == []
    assert usage.total_bytes == 0
    svc.clear_downloads(None, catalog=Mock())  # must not raise
    svc.clear_scratch(None)


@pytest.mark.unit
def test_clears_are_idempotent_on_missing_roots(tmp_path: Path) -> None:
    # No data tree created — clearing must create the empty root, not crash.
    deployment = _deployment(tmp_path)
    svc.clear_downloads(deployment, catalog=Mock())
    svc.clear_scratch(deployment)
    assert Path(deployment.cache.dir).exists()
    assert (tmp_path / "scratch").exists()


@pytest.mark.unit
def test_manifest_online_vs_offline_targets(tmp_path: Path) -> None:
    dep = _deployment(tmp_path)
    online = {
        t.key: t for t in svc.build_reset_manifest(dep, operation="factory_reset")
    }
    offline = {
        t.key: t for t in svc.build_reset_manifest(dep, operation="offline_reset")
    }
    # Online: global DB is a logical purge, never a filesystem removal.
    assert online["global_db"].online_action == "logical_purge"
    assert "global_db_companion.wal" not in online  # sidecars are offline-only
    assert online["control_db"].online_action == "none"
    # Offline: global DB + verified companions are physically removed.
    assert offline["global_db"].offline_action == "remove"
    assert offline["global_db_companion.wal"].offline_action == "remove"
    assert offline["control_db"].offline_action == "remove"
    assert offline["control_db_companion-wal"].offline_action == "remove"
    assert offline["control_db_companion-shm"].offline_action == "remove"


@pytest.mark.unit
def test_validate_rejects_symlinked_root(tmp_path: Path) -> None:
    dep = _deployment(tmp_path)
    real = tmp_path / "elsewhere"
    real.mkdir()
    (tmp_path / "scratch").symlink_to(real)  # scratch root is a symlink
    manifest = svc.build_reset_manifest(dep, operation="factory_reset")
    with pytest.raises(MaintenanceSafetyError) as ei:
        svc.validate_reset_manifest(manifest, dep)
    assert "scratch" in ei.value.categories


@pytest.mark.unit
def test_validate_rejects_overlap_and_collision(tmp_path: Path) -> None:
    # Point two categories at the same directory → collision + overlap, both refused.
    dep = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "scratch"),  # == scratch root
                "uploads_dir": str(tmp_path / "uploads"),
            }
        }
    )
    manifest = svc.build_reset_manifest(dep, operation="factory_reset")
    with pytest.raises(MaintenanceSafetyError) as ei:
        svc.validate_reset_manifest(manifest, dep)
    assert {"scratch", "project_dbs"} <= set(ei.value.categories)


@pytest.mark.unit
def test_validate_rejects_data_dir_itself(tmp_path: Path) -> None:
    dep = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
                "uploads_dir": str(tmp_path),  # uploads == data_dir → protected anchor
            }
        }
    )
    manifest = svc.build_reset_manifest(dep, operation="factory_reset")
    with pytest.raises(MaintenanceSafetyError) as ei:
        svc.validate_reset_manifest(manifest, dep)
    assert "uploads" in ei.value.categories


@pytest.mark.unit
def test_offline_remove_deletes_targets(seeded: DeploymentConfig) -> None:
    control_db = Path(seeded.storage.data_dir) / "global.sqlite"
    control_db.write_text("control")
    Path(f"{control_db}-wal").write_text("wal")
    Path(f"{control_db}-shm").write_text("shm")
    resolved = svc.validate_reset_manifest(
        svc.build_reset_manifest(seeded, operation="offline_reset"), seeded
    )
    assert svc.remove_offline_targets(resolved) == []  # no failures
    assert not Path(seeded.storage.global_db_path).exists()  # file removed
    assert not control_db.exists()
    assert not Path(f"{control_db}-wal").exists()
    assert not Path(f"{control_db}-shm").exists()
    assert not (Path(seeded.storage.data_dir) / "scratch").exists()


@pytest.mark.unit
def test_storage_usage_flags_overlap_with_null_total(tmp_path: Path) -> None:
    dep = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "scratch"),  # overlaps scratch
            }
        }
    )
    usage = svc.storage_usage(dep)  # read-only: must NOT raise
    assert usage.total_bytes is None
    assert usage.warnings


@pytest.mark.unit
def test_curated_integrity_audit_and_repair_retire_stale_observations(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    with duckdb_backend(tmp_path) as _db:
        backend = _db.open_project_backend(ProjectId(uuid4()))
        ftype = backend.feature_type.upsert_feature_type(
            type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
        )
        source = backend.source_catalog.register_or_get_source(
            slot_name="population",
            provider="test",
            storage_type="raster",
            integration_role="population",
            loader="raster_grid_loader",
            upstream_version="v1",
            preset_id=None,
            citation={
                "title": "Test",
                "attribution": "Test",
                "license": "CC0-1.0",
                "citations": ["Test"],
            },
        )
        poly_wkb = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"
        run1 = IngestionRunId(uuid4())
        [old_feature] = backend.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=ftype.id,
                    type_slug="grid_cell",
                    source_id=source.id,
                    ingestion_run_id=run1,
                    geometry_wkb_hex=poly_wkb,
                    source_record_ref="old",
                    valid_from=datetime.now(UTC),
                )
            ]
        )
        backend.observation.write_current_observations(
            [
                ObservationWrite(
                    feature_id=old_feature.id,
                    source_id=source.id,
                    ingestion_run_id=run1,
                    attribute_key="population_total",
                    value_type="numeric",
                    value_numeric=10.0,
                    valid_from=datetime.now(UTC),
                )
            ]
        )

        run2 = IngestionRunId(uuid4())
        backend.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=ftype.id,
                    type_slug="grid_cell",
                    source_id=source.id,
                    ingestion_run_id=run2,
                    geometry_wkb_hex=poly_wkb,
                    source_record_ref="new",
                    valid_from=datetime.now(UTC),
                )
            ]
        )

        audit = svc.audit_curated_integrity(backend)
        assert audit.current_observations_on_retired_features == 1
        assert audit.choropleth_coverage[0].features_missing_current_value == 1

        repaired = svc.repair_curated_integrity(backend)
        assert repaired.current_observations_on_retired_features == 0
        assert repaired.choropleth_coverage[0].features_missing_current_value == 1


@pytest.mark.unit
def test_audit_skips_unstored_heat_layers(tmp_path: Path) -> None:
    """Population is always audited, a heat input once it is stored. One whose file is
    gone is stored: both parts of the audit name it."""
    with duckdb_backend(tmp_path) as _db:
        backend = _db.open_project_backend(ProjectId(uuid4()))
        squares = write_grid(backend, {"a": (0, 0), "b": (0, 1)})

        def coverage() -> dict[str, tuple[str, int, int]]:
            return {
                issue.attribute_key: (
                    issue.type_slug,
                    issue.current_features,
                    issue.features_missing_current_value,
                )
                for issue in svc.audit_curated_integrity(backend).choropleth_coverage
            }

        assert coverage() == {"population_total": ("grid_cell", 2, 2)}

        write_layer(backend, "imr", {squares["a"]: 50.0, squares["b"]: None})
        assert coverage() == {
            "population_total": ("grid_cell", 2, 2),
            "imr": ("grid_cell", 2, 1),
        }

        [file] = backend.grid_layers.files()
        file.unlink()
        assert coverage()["imr"] == ("grid_cell", 2, 2)
        unreadable = svc.audit_curated_integrity(backend).unreadable_grid_layers
        assert [layer.name for layer in unreadable] == ["imr"]


def _plane_with_pins(tmp_path: Path) -> tuple[Any, dict[str, str]]:
    """A control plane holding two projects and pins that are, or are not, replaced
    in place by their upstream."""
    from ghsci.storage.interfaces.cache_catalog import ProjectSourcePin
    from ghsci.storage.sqlite._serde import to_timestamp_text
    from ghsci.storage.sqlite.backend import SqliteControlPlane
    from ghsci.storage.sqlite.transaction import atomic

    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    now = datetime(2026, 12, 1, tzinfo=UTC)
    ids = {"a": str(uuid4()), "b": str(uuid4())}
    for key, project_id in ids.items():
        with atomic(plane._con):  # noqa: SLF001
            plane._con.execute(  # noqa: SLF001
                "INSERT INTO projects (id, codename, name, created_at) "
                "VALUES (?,?,?,?)",
                (project_id, key, f"Project {key}", to_timestamp_text(now)),
            )

    def pin(project: str, role: str, part: str, in_place: bool | None) -> None:
        resolved = (
            None
            if in_place is None
            else json.dumps({"metadata": {"replaced_in_place": in_place}})
        )
        plane.cache_catalog.pin_project_source(
            ProjectSourcePin(
                project_id=project,
                loader_role=role,
                source_part=part,
                provider="x",
                source_key=f"{role}{part}",
                identity_sha256="i",
                selected_at=now,
                resolved_json=resolved,
            )
        )

    pin(ids["a"], "osm", "", True)
    pin(ids["a"], "population", "", False)
    pin(ids["a"], "gtfs", "feed-1", True)
    pin(ids["a"], "gtfs", "feed-2", None)
    pin(ids["a"], "urban_heat", "age_structure/ESP", True)
    pin(ids["b"], "population", "", False)
    return plane, ids


@pytest.mark.unit
def test_clear_downloads_keeps_pins(tmp_path: Path, seeded: DeploymentConfig) -> None:
    plane, ids = _plane_with_pins(tmp_path)
    try:
        catalog = plane.cache_catalog
        before = catalog.list_project_sources(ids["a"], "osm")
        assert len(before) == 1
        svc.clear_downloads(seeded, catalog=catalog)
        assert catalog.list_project_sources(ids["a"], "osm") == before
        assert catalog.list_project_sources(ids["b"], "population")
    finally:
        plane.close()


@pytest.mark.unit
def test_pinned_projects_lists_replaced_in_place_sources_only(tmp_path: Path) -> None:
    plane, ids = _plane_with_pins(tmp_path)
    try:
        listed = svc.pinned_projects(plane.cache_catalog)
        assert [(p.project_id, p.name, p.datasets) for p in listed] == [
            (
                ids["a"],
                "Project a",
                [
                    "Transit timetable feed-1",
                    "OpenStreetMap extract",
                    "WorldPop age structure",
                ],
            )
        ]
    finally:
        plane.close()


@pytest.mark.unit
def test_dataset_names_match_the_ones_loaders_report() -> None:
    """The dialog names a source as the loader's ``SourcePinUnavailable`` does,
    from the one map in ``ghsci.loaders.pins``."""
    from ghsci.loaders.builtins import osm
    from ghsci.loaders.pins import URBAN_HEAT_DATASETS, dataset_name

    assert svc.dataset_name is dataset_name
    assert dataset_name("osm", "") == osm._OSM_DATASET  # noqa: SLF001
    for part, name in URBAN_HEAT_DATASETS.items():
        assert dataset_name("urban_heat", part) == name
        assert dataset_name("urban_heat", f"{part}/ESP") == name
    # Written in the loaders' messages as literals.
    assert dataset_name("population", "") == "Population"
    assert dataset_name("gtfs", "f-1") == "Transit timetable f-1"
