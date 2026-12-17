"""Tier 4 — DuckDB project-file compaction returns pruned bytes to the OS.

DuckDB frees deleted blocks for reuse but never shrinks the file. After a
retention prune the working set can be a fraction of the file, and
``compact_project_storage`` (copy into a fresh file + atomic swap) is the only
way to hand the difference back. The test proves the three things that matter:
the file shrinks, the surviving data is byte-equal, and a busy project is
refused rather than raced.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.storage.ids import ConfigSnapshotId, ProjectId, TaskId
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from ghsci.storage.interfaces.project_config import ProjectInUseError
from tests._support.backends import CONTRACT_BACKENDS, open_backend, open_project

pytestmark = pytest.mark.integration


def _bulk_rows(backend, project_backend, n: int) -> None:  # noqa: ANN001
    from tests.contract.test_indicator_report_serving_contract import (
        _def,
        _manifest,
        _seed_feature,
    )

    project_backend.indicator_catalog.sync(
        _manifest(defs=[_def("pop_per_sqkm")], h=f"h-{uuid4().hex[:6]}")
    )
    feat_id, _, _, _ = _seed_feature(project_backend)
    rs = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint=f"fp-{uuid4().hex[:8]}",
        code_version="test",
    )
    # Many rows against one feature would trip the per-set duplicate-feature
    # guard, so write one wide lineage payload per row via distinct sets? No —
    # one set, one feature, but a fat lineage blob repeated n times at the SET
    # level is not possible either. The cheapest honest bulk: n sets of one
    # row each, each with a distinct fingerprint.
    project_backend.indicator_result.write_results_and_complete(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=1.0,
                lineage_json={"pad": "x" * 2000},
                computed_at=datetime.now(UTC),
            )
        ],
        completed_at=datetime.now(UTC),
    )
    for _ in range(n):
        extra = project_backend.indicator_result.open_result_set(
            indicator_slug="pop_per_sqkm",
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            network_mode="walking",
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="h",
            parameters_json={"pad": "x" * 512},
            input_fingerprint=f"fp-{uuid4().hex}",
            code_version="test",
        )
        project_backend.indicator_result.write_results_and_complete(
            extra.id,
            [
                IndicatorResultRow(
                    result_set_id=extra.id,
                    feature_id=feat_id,
                    value_type="numeric",
                    value_numeric=2.0,
                    lineage_json={"pad": "y" * 2000},
                    computed_at=datetime.now(UTC),
                )
            ],
            completed_at=datetime.now(UTC),
        )


def test_compaction_shrinks_the_file_and_keeps_the_data(tmp_path: Path) -> None:
    with open_backend("duckdb", tmp_path) as backend:
        opened = open_project(backend)
        project_backend = opened.backend
        project_id = ProjectId(opened.project_id)
        _bulk_rows(backend, project_backend, 400)

        # Retention: everything but the newest set is history.
        report = project_backend.indicator_result.prune_result_history(
            ephemeral_slugs_to_grain={}
        )
        assert report.superseded_sets_deleted == 400
        survivor = project_backend.indicator_result.find_latest_succeeded_result_set(
            indicator_slug="pop_per_sqkm", scenario_id=None, network_mode="walking"
        )
        assert survivor is not None
        backend.close_project_backend(project_id)

        before, after = backend.compact_project_storage(project_id)
        assert after < before, f"no shrink: {before} -> {after}"

        # The survivor is byte-identical through the swap.
        reopened = backend.open_project_backend(project_id)
        again = reopened.indicator_result.get_result_set(survivor.id)
        assert again == survivor
        rows = reopened.indicator_result.list_results(survivor.id)
        assert len(rows) == 1


def test_compaction_leaves_geometry_unshredded(tmp_path: Path) -> None:
    """The fresh file is opened like every project file: DuckDB 2.0 creates
    files that can shred, and past 30,000 uniform rows its default would."""
    from tests.contract.test_indicator_report_serving_contract import _seed_feature

    with open_backend("duckdb", tmp_path) as backend:
        opened = open_project(backend)
        project_id = ProjectId(opened.project_id)
        _seed_feature(opened.backend)
        opened.backend.feature._con.execute(  # noqa: SLF001
            "INSERT INTO curated.feature SELECT f.* REPLACE ("
            " uuid() AS id, 'copy_' || i AS source_record_ref,"
            " ST_Point(-15.4 + i * 1e-5, 28.1 + i * 1e-5) AS geometry)"
            " FROM curated.feature f, range(33600) r(i)"
        )
        # Only a uniformly typed column shreds, so the seed polygon goes.
        opened.backend.feature._con.execute(  # noqa: SLF001
            "DELETE FROM curated.feature WHERE source_record_ref NOT LIKE 'copy_%'"
        )
        backend.close_project_backend(project_id)

        backend.compact_project_storage(project_id)

        reopened = backend.open_project_backend(project_id)
        segments = reopened.feature._con.execute(  # noqa: SLF001
            "SELECT DISTINCT segment_type FROM pragma_storage_info('curated.feature')"
            " WHERE column_name = 'geometry'"
        ).fetchall()
        assert ("GEOMETRY",) in segments and ("DOUBLE",) not in segments


def test_a_compacted_file_stays_readable_by_the_previous_release(
    tmp_path: Path,
) -> None:
    """A rollback restores no database: 1.5.x must still open what 2.0 created."""
    with open_backend("duckdb", tmp_path) as backend:
        opened = open_project(backend)
        project_id = ProjectId(opened.project_id)

        def storage_version() -> str:
            con = backend.open_project_backend(project_id).feature._con  # noqa: SLF001
            ((tags,),) = con.execute(
                "SELECT tags FROM duckdb_databases() WHERE NOT internal"
            ).fetchall()
            return tags["storage_version"]

        assert storage_version() == "v1.0.0+"
        backend.close_project_backend(project_id)
        backend.compact_project_storage(project_id)
        assert storage_version() == "v1.0.0+"


def test_compaction_refuses_a_busy_project(tmp_path: Path) -> None:
    """Busy means ANOTHER holder (a worker in a different process). An
    in-process open backend is not busy — the exclusive claim closes it, the
    same as project deletion does."""
    from ghsci.storage.project_lease import ProjectDbLease

    with open_backend("duckdb", tmp_path) as backend:
        opened = open_project(backend)
        project_id = ProjectId(opened.project_id)
        backend.close_project_backend(project_id)
        db_path = (
            Path(backend._deployment.storage.project_db_dir)  # noqa: SLF001
            / str(project_id)
            / "project.duckdb"
        )
        foreign = ProjectDbLease(db_path, role="worker")
        foreign.acquire()
        try:
            with pytest.raises(ProjectInUseError):
                backend.compact_project_storage(project_id)
        finally:
            foreign.release()


def test_reclaim_project_space_end_to_end(tmp_path: Path) -> None:
    """The maintenance service's retention report, then the compaction the route
    runs after it (tiles skipped with no published generation — refusing to
    guess a current one). Dry run first, byte-identical counts, nothing touched."""
    from ghsci.api.maintenance_service import reclaim_project_space
    from tests._support.workflow_plane import make_control_plane

    plane = make_control_plane(tmp_path)

    with open_backend("duckdb", tmp_path) as backend:
        opened = open_project(backend)
        project_backend = opened.backend
        project_id = ProjectId(opened.project_id)
        _bulk_rows(backend, project_backend, 50)
        backend.close_project_backend(project_id)

        preview = reclaim_project_space(backend, plane, opened.project_id, dry_run=True)
        assert preview.dry_run is True
        assert preview.superseded_sets_deleted == 50
        assert preview.db_bytes_before == 0  # compaction is the route's

        report = reclaim_project_space(backend, plane, opened.project_id, dry_run=False)
        assert report.superseded_sets_deleted == 50
        assert report.tile_generations_pruned == 0  # nothing published, no guessing
        before, after = backend.compact_project_storage(project_id)
        assert after < before


@pytest.mark.parametrize("backend_kind", CONTRACT_BACKENDS)
def test_reclaim_reports_raster_bytes(backend_kind: str, tmp_path: Path) -> None:
    """A raster no current result set names is reclaimed, and counted, while every
    current one stays; the dry run reports the same bytes and removes nothing."""
    from ghsci.api.maintenance_service import reclaim_project_space
    from ghsci.orchestration.rasters import publish_rasters
    from tests._support.workflow_plane import make_control_plane
    from tests.integration.test_raster_publication import _seed_grid, _seed_results

    plane = make_control_plane(tmp_path)

    with open_backend(backend_kind, tmp_path) as backend:
        opened = open_project(backend)
        artifacts = backend.project_lifecycle.artifacts_dir(opened.project_id)
        _seed_grid(opened.backend, tmp_path)
        _seed_results(opened.backend)
        current = publish_rasters(opened.backend, artifacts).keys
        assert current
        directory = artifacts / "rasters"
        stale = directory / f"{'0' * 64}.json"
        stale.write_bytes(b"x" * 100)

        def on_disk() -> set[str]:
            return {path.stem for path in directory.glob("*.json")}

        preview = reclaim_project_space(backend, plane, opened.project_id, dry_run=True)
        assert preview.raster_bytes_pruned == 100
        assert on_disk() == current | {stale.stem}

        report = reclaim_project_space(backend, plane, opened.project_id, dry_run=False)
        assert report.raster_bytes_pruned == 100
        assert on_disk() == current


@pytest.mark.parametrize("backend_kind", CONTRACT_BACKENDS)
def test_reclaim_removes_the_grid_files_nothing_names(
    backend_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dry run removes nothing; a failed prune does not fail the reclaim."""
    from ghsci.api.maintenance_service import reclaim_project_space
    from ghsci.storage.grid_layers import GridLayers
    from tests._support.grid import write_grid, write_layer
    from tests._support.workflow_plane import make_control_plane

    plane = make_control_plane(tmp_path)
    with open_backend(backend_kind, tmp_path) as backend:
        opened = open_project(backend)
        (square,) = write_grid(opened.backend, {"a": (0, 0)}).values()
        write_layer(opened.backend, "lst_c", {square: 1.0})
        directory = backend.project_lifecycle.grid_dir(opened.project_id)
        (current,) = directory.iterdir()
        orphan = directory / f"{'0' * 64}.tif"
        orphan.write_bytes(b"x")

        def reclaim(*, dry_run: bool) -> set[Path]:
            reclaim_project_space(backend, plane, opened.project_id, dry_run=dry_run)
            return set(directory.iterdir())

        assert reclaim(dry_run=True) == {current, orphan}
        with monkeypatch.context() as patch:
            patch.setattr(GridLayers, "prune", _fail)
            assert reclaim(dry_run=False) == {current, orphan}
        assert reclaim(dry_run=False) == {current}


def _fail(*_: object) -> int:
    raise RuntimeError("unreadable")
