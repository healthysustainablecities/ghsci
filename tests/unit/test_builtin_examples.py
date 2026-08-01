"""Built-in example fixture reconcile — seed / heal / drift-reset semantics.

Covers ``ghsci.api.builtin_examples.reconcile_builtin_examples`` against a real
ephemeral DuckDB backend (the standard unit seam). The route-level 403
delete-guard reads ``BUILTIN_EXAMPLE_CODENAMES``; its membership is asserted here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from ghsci.api.builtin_examples import (
    BUILTIN_EXAMPLE_CODENAMES,
    reconcile_builtin_examples,
)
from ghsci.catalog.resolution import hash_project_config
from ghsci.settings.examples import (
    LAS_PALMAS_EXAMPLE_CODENAME,
    las_palmas_example_config,
)
from ghsci.settings.project_config import ProjectConfig
from ghsci.storage.ids import ProjectId
from tests._support.duckdb_backend import duckdb_backend


def _example_hash() -> str:
    return hash_project_config(las_palmas_example_config())[1]


def _seed_applied_project(backend: object, cfg: ProjectConfig) -> ProjectId:
    """A project with one *succeeded* apply run whose snapshot is ``cfg`` — i.e.
    materialized data built from ``cfg``. Returns its id."""
    pid = ProjectId(uuid4())
    backend.project_config.save_intent(pid, cfg)  # type: ignore[attr-defined]
    snap = backend.project_config.create_snapshot(  # type: ignore[attr-defined]
        pid, cfg, source="api", code_version="t"
    )
    run = backend.run.open_run(  # type: ignore[attr-defined]
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="data_preparation",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    backend.run.complete_run(  # type: ignore[attr-defined]
        run.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    return pid


def test_reconcile_seeds_example_when_absent(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        reconcile_builtin_examples(backend)

        projects = backend.project_config.list_projects()
        assert len(projects) == 1
        assert projects[0].codename == LAS_PALMAS_EXAMPLE_CODENAME
        # Seeded draft round-trips to the frozen config, and there's no data yet.
        draft = backend.project_config.get_draft(projects[0].id)
        assert draft is not None
        assert hash_project_config(ProjectConfig.model_validate(draft))[1] == (
            _example_hash()
        )
        assert (
            backend.run.latest_succeeded(projects[0].id, kind="data_preparation")
            is None
        )


def test_reconcile_leaves_current_example_untouched(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        pid = _seed_applied_project(backend, las_palmas_example_config())

        reconcile_builtin_examples(backend)

        # Data was built from the current config → NOT wiped; no duplicate row.
        assert backend.run.latest_succeeded(pid, kind="data_preparation") is not None
        assert len(backend.project_config.list_projects()) == 1

        # Idempotent: a second pass is a no-op on the steady state.
        reconcile_builtin_examples(backend)
        assert backend.run.latest_succeeded(pid, kind="data_preparation") is not None
        assert len(backend.project_config.list_projects()) == 1


def test_reconcile_resets_data_when_config_drifted(tmp_path: Path) -> None:
    # A "previous version" of the example: same codename, different hash.
    old = las_palmas_example_config().model_copy(update={"target_year": 2020})
    assert hash_project_config(old)[1] != _example_hash()

    with duckdb_backend(tmp_path) as backend:
        pid = _seed_applied_project(backend, old)
        assert backend.run.latest_succeeded(pid, kind="data_preparation") is not None

        reconcile_builtin_examples(backend)

        # Stale data (built from the old snapshot) is wiped — reset deletes runs.
        assert backend.run.latest_succeeded(pid, kind="data_preparation") is None
        # And the draft is healed to the current frozen config.
        draft = backend.project_config.get_draft(pid)
        assert draft is not None
        assert hash_project_config(ProjectConfig.model_validate(draft))[1] == (
            _example_hash()
        )
        assert len(backend.project_config.list_projects()) == 1


def test_example_codename_is_delete_protected() -> None:
    assert LAS_PALMAS_EXAMPLE_CODENAME in BUILTIN_EXAMPLE_CODENAMES
