"""Built-in example fixture reconcile — seed / heal / drift-reset semantics.

Covers ``ghsci.api.builtin_examples.reconcile_builtin_examples`` against a real
ephemeral DuckDB backend (the standard unit seam). The route-level 403
delete-guard reads ``is_builtin_fixture``; the identity it encodes — unowned AND
a built-in codename — is what the reconcile must share, so users' owned copies
of the example are never reconciled.
"""

from __future__ import annotations

import json
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api import builtin_examples
from ghsci.api.builtin_examples import (
    _stable_example_config_hash,
    ensure_builtin_example,
    reconcile_builtin_examples,
)
from ghsci.catalog.resolution import hash_project_config
from ghsci.settings import examples
from ghsci.settings.examples import (
    BUILTIN_EXAMPLE_CODENAMES,
    LAS_PALMAS_2025_CODENAME,
    LAS_PALMAS_CODENAME,
    las_palmas_template,
)
from ghsci.settings.project_config import ProjectConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import ProjectRecord
from ghsci.storage.interfaces.workflow import (
    PhaseOutputRow,
    PhaseRunRow,
    WorkflowRunRow,
)
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane


@pytest.fixture(autouse=True)
def _one_example(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reconcile's mechanics, on one fixture: these tests count rows and
    unpack them. Every example of the registry is
    ``test_every_builtin_example_is_seeded_and_cloned``'s."""
    monkeypatch.setattr(builtin_examples, "BUILTIN_EXAMPLES", [las_palmas_template])


def _example_hash() -> str:
    return hash_project_config(las_palmas_template())[1]


def test_example_fixture_hash_ignores_immutable_release_prefix() -> None:
    current = las_palmas_template()
    relocated = current.model_dump(mode="json", by_alias=True)
    old_root = "/opt/ghsci/releases/old/venv/lib/python3.13/site-packages"
    relocated["region"]["path"] = (  # type: ignore[index]
        f"{old_root}/ghsci/loaders/data/las_palmas_urban_study_region.geojson"
    )
    relocated["sources"]["population"]["params"]["source_path"] = (  # type: ignore[index]
        f"{old_root}/ghsci/loaders/data/las_palmas_ghs_pop_e2020_r2022a.tif"
    )
    relocated["sources"]["gtfs"][0]["params"]["source_path"] = (  # type: ignore[index]
        f"{old_root}/ghsci/loaders/data/las_palmas_gtfs_guaguas_20230222.zip"
    )

    assert _stable_example_config_hash(ProjectConfig.model_validate(relocated)) == (
        _stable_example_config_hash(current)
    )


def test_example_fixture_hash_preserves_non_package_paths() -> None:
    current = las_palmas_template()
    changed = current.model_dump(mode="json", by_alias=True)
    changed["region"]["path"] = (  # type: ignore[index]
        "/uploads/las_palmas_urban_study_region.geojson"
    )

    assert _stable_example_config_hash(ProjectConfig.model_validate(changed)) != (
        _stable_example_config_hash(current)
    )


def _seed_applied_project(
    plane: SqliteControlPlane, backend: object, cfg: ProjectConfig
) -> ProjectId:
    """An unowned project materialized from ``cfg`` (see ``_record_build``)."""
    pid = ProjectId(uuid4())
    seed_project(plane.project_config, pid, cfg)
    _record_build(plane, backend, pid, cfg)
    return pid


def _record_build(
    plane: SqliteControlPlane, backend: object, pid: ProjectId, cfg: ProjectConfig
) -> None:
    """A snapshot of ``cfg`` and an artifact built from it — i.e. materialized
    data built from ``cfg``. ``reset_project`` removes the project's artifacts,
    so the file doubles as the wipe tripwire: ``_has_build`` is False once the
    data is gone."""
    plane.project_config.create_snapshot(pid, cfg, source="api", code_version="t")
    built = _built_marker(backend, pid)
    built.parent.mkdir(parents=True, exist_ok=True)
    built.write_text("built")


def _built_marker(backend: object, pid: ProjectId) -> Path:
    artifacts: Path = backend.project_lifecycle.artifacts_dir(pid)  # type: ignore[attr-defined]
    return artifacts / "built"


def _has_build(backend: object, pid: ProjectId) -> bool:
    """Whether the data built for the project survives."""
    return _built_marker(backend, pid).exists()


def _publish_build(
    plane: SqliteControlPlane, pid: ProjectId, cfg: ProjectConfig
) -> None:
    """Publish a data-preparation output whose workflow pins ``cfg`` — the
    provenance the reconcile's drift check reads off the control plane."""
    snap = plane.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    now = datetime.now(UTC)
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=str(pid),
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase="data_preparation",
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="succeeded",
            config_snapshot_id=str(snap.id),
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="t",
            code_version="t",
            trace_context=None,
            created_at=now,
        )
    )
    phase = PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow.id,
        phase_key="data_preparation",
        phase_version=1,
        position=100,
        status="succeeded",
        created_at=now,
    )
    plane.workflow.create_phases([phase])
    plane.phase_output.publish(
        PhaseOutputRow(
            id=str(uuid4()),
            project_id=str(pid),
            scenario_id=None,
            scenario_key="",
            phase_key="data_preparation",
            phase_version=1,
            generation=1,
            phase_run_id=phase.id,
            input_fingerprint="fp",
            created_at=now,
        ),
        invalidates=[],
        now=now,
    )


def _edit_description(
    plane: SqliteControlPlane, project: ProjectRecord, text: str
) -> None:
    """A user's autosave: the draft, with one field changed."""
    draft = plane.project_config.get_draft(project.id)
    assert draft is not None
    plane.project_config.save_draft(
        project.id,
        name=project.name,
        codename=project.codename,
        config={**draft, "description": text},
    )


def _description(plane: SqliteControlPlane, project: ProjectRecord) -> object:
    draft = plane.project_config.get_draft(project.id)
    assert draft is not None
    return draft["description"]


def test_reconcile_seeds_example_when_absent(tmp_path: Path) -> None:
    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        reconcile_builtin_examples(backend, plane, backend.project_anchor)

        projects = plane.project_config.list_projects()
        assert len(projects) == 1
        assert projects[0].codename == LAS_PALMAS_CODENAME
        # Seeded draft round-trips to the frozen config, and there's no data yet.
        draft = plane.project_config.get_draft(projects[0].id)
        assert draft is not None
        assert ProjectConfig.model_validate(draft) == las_palmas_template()
        assert not _has_build(backend, projects[0].id)


def test_reconcile_leaves_current_example_untouched(tmp_path: Path) -> None:
    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        pid = _seed_applied_project(plane, backend, las_palmas_template())

        reconcile_builtin_examples(backend, plane, backend.project_anchor)

        # Data was built from the current config → NOT wiped; no duplicate row.
        assert _has_build(backend, pid)
        assert len(plane.project_config.list_projects()) == 1

        # Idempotent: a second pass is a no-op on the steady state.
        reconcile_builtin_examples(backend, plane, backend.project_anchor)
        assert _has_build(backend, pid)
        assert len(plane.project_config.list_projects()) == 1


def test_reconcile_resets_data_when_config_drifted(tmp_path: Path) -> None:
    # A "previous version" of the example: same codename, different hash.
    # Provenance comes from the workflow publication chain, so the drift is a
    # published data-preparation output whose workflow pins the OLD snapshot.
    # The built artifact is the wipe tripwire — ``reset_project`` removes it,
    # so ``_has_build`` observes it.
    old = las_palmas_template().model_copy(update={"target_year": 2020})
    assert hash_project_config(old)[1] != _example_hash()

    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        pid = _seed_applied_project(plane, backend, old)
        assert _has_build(backend, pid)
        _publish_build(plane, pid, old)
        reconcile_builtin_examples(backend, plane, backend.project_anchor)

        # Stale data (built from the old snapshot) is wiped.
        assert not _has_build(backend, pid)
        # And the draft is healed to the current frozen config.
        draft = plane.project_config.get_draft(pid)
        assert draft is not None
        assert ProjectConfig.model_validate(draft) == las_palmas_template()
        assert len(plane.project_config.list_projects()) == 1


@pytest.mark.parametrize("section", ["green_space", "urban_heat"])
def test_reconcile_keeps_a_build_whose_snapshot_holds_a_removed_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section: str
) -> None:
    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        pid = _seed_applied_project(plane, backend, las_palmas_template())
        get_snapshot = plane.project_config.get_snapshot

        def as_written_before_the_removal(snapshot_id: Any) -> Any:
            snapshot = get_snapshot(snapshot_id)
            raw = json.loads(snapshot.config_json)
            raw[section]["enabled"] = False
            return snapshot.model_copy(update={"config_json": json.dumps(raw)})

        monkeypatch.setattr(
            plane.project_config, "get_snapshot", as_written_before_the_removal
        )
        _publish_build(plane, pid, las_palmas_template())
        reconcile_builtin_examples(backend, plane, backend.project_anchor)

        assert _has_build(backend, pid)


def test_reconcile_leaves_a_users_copy_alone(tmp_path: Path) -> None:
    """An account's clone keeps the fixture's codename (codenames are unique
    per OWNER) and is the newest ``las-palmas`` row — the one a codename-only
    lookup picked, clobbering the user's draft on every boot."""
    alice = str(uuid4())
    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        reconcile_builtin_examples(
            backend, plane, backend.project_anchor
        )  # boot 1 seeds the fixture
        ensure_builtin_example(plane, backend.project_anchor, alice)
        (mine,) = plane.project_config.list_projects_for_owner(alice)
        (fixture,) = [
            p for p in plane.project_config.list_projects() if p.owner_id is None
        ]
        assert plane.project_config.list_projects()[0].id == mine.id  # newest
        _edit_description(plane, mine, "ALICE EDITED THIS")
        _edit_description(plane, fixture, "TAMPERED")

        reconcile_builtin_examples(backend, plane, backend.project_anchor)  # boot 2

        assert _description(plane, mine) == "ALICE EDITED THIS"
        # The fixture itself is still not persistently modifiable.
        assert _description(plane, fixture) == las_palmas_template().description
        assert len(plane.project_config.list_projects()) == 2


def test_reconcile_reseeds_the_fixture_beside_a_transferred_one(
    tmp_path: Path,
) -> None:
    """An ownership transfer (§6.5), or an adoption from before adoption
    skipped fixtures, hands the fixture itself to a user. That row is theirs
    now: left alone, and a fresh unowned fixture is seeded."""
    admin = str(uuid4())
    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        reconcile_builtin_examples(backend, plane, backend.project_anchor)
        (seeded,) = plane.project_config.list_projects()
        draft = plane.project_config.get_draft(seeded.id)
        assert draft is not None
        plane.project_config.transfer_owner_and_draft(
            seeded.id, owner_id=admin, config=draft
        )
        (transferred,) = plane.project_config.list_projects_for_owner(admin)
        _edit_description(plane, transferred, "ADMIN EDITED THIS")

        reconcile_builtin_examples(backend, plane, backend.project_anchor)

        assert _description(plane, transferred) == "ADMIN EDITED THIS"
        (fixture,) = [
            p for p in plane.project_config.list_projects() if p.owner_id is None
        ]
        assert fixture.codename == LAS_PALMAS_CODENAME
        assert fixture.id != transferred.id


def test_reconcile_never_resets_a_users_data(tmp_path: Path) -> None:
    """With the control plane present, a user's copy built under a config that
    differs from the frozen definition — their own edit, or an older definition
    (#497 changed the buffer) — must keep its data. Only the fixture is reset."""
    alice = str(uuid4())
    edited = las_palmas_template().model_copy(update={"target_year": 2020})
    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        reconcile_builtin_examples(backend, plane, backend.project_anchor)
        ensure_builtin_example(plane, backend.project_anchor, alice)
        (mine,) = plane.project_config.list_projects_for_owner(alice)
        plane.project_config.save_draft(
            mine.id,
            name=mine.name,
            codename=mine.codename,
            config=edited.model_dump(mode="json", by_alias=True),
        )
        _record_build(plane, backend, mine.id, edited)
        _publish_build(plane, mine.id, edited)
        reconcile_builtin_examples(backend, plane, backend.project_anchor)

        assert _has_build(backend, mine.id)
        draft = plane.project_config.get_draft(mine.id)
        assert draft is not None
        assert draft["target_year"] == 2020


def test_drift_reset_stops_serving_the_build_and_is_not_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The wipe must take the serving projection with it. Left current, Analysis
    # reads the wiped phases as current, and the drift check keeps reading the
    # old publication's hash — wiping the fixture again on every boot.
    old = las_palmas_template().model_copy(update={"target_year": 2020})

    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        pid = _seed_applied_project(plane, backend, old)
        resets: list[ProjectId] = []
        wipe = backend.reset_project

        def _counting_reset(project_id: ProjectId) -> None:
            resets.append(project_id)
            wipe(project_id)

        monkeypatch.setattr(backend, "reset_project", _counting_reset)
        _publish_build(plane, pid, old)

        reconcile_builtin_examples(backend, plane, backend.project_anchor)
        assert resets == [pid]
        state = plane.phase_output.get_current(str(pid), "", "data_preparation")
        assert state is None or state.stale_since is not None

        reconcile_builtin_examples(
            backend, plane, backend.project_anchor
        )  # the next boot
        assert resets == [pid]


def test_example_codename_is_delete_protected() -> None:
    assert LAS_PALMAS_CODENAME in BUILTIN_EXAMPLE_CODENAMES
    assert LAS_PALMAS_2025_CODENAME in BUILTIN_EXAMPLE_CODENAMES


def test_every_builtin_example_is_seeded_and_cloned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both Las Palmas examples, the one on the latest map and the pinned
    reference run: one unowned fixture each, and one copy each per account. The
    reference run's codename does not start ``las-palmas_``, so the first
    example's copy is not taken for it (``_clone_for_owner``)."""
    monkeypatch.setattr(builtin_examples, "BUILTIN_EXAMPLES", examples.BUILTIN_EXAMPLES)
    owner = str(uuid4())
    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        reconcile_builtin_examples(backend, plane, backend.project_anchor)
        ensure_builtin_example(plane, backend.project_anchor, owner)

        fixtures = {
            p.codename
            for p in plane.project_config.list_projects()
            if p.owner_id is None
        }
        assert fixtures == {LAS_PALMAS_CODENAME, LAS_PALMAS_2025_CODENAME}
        owned = plane.project_config.list_projects_for_owner(owner)
        assert sorted(p.codename for p in owned) == sorted(fixtures)


def test_ensure_clones_the_example_for_a_new_account(tmp_path: Path) -> None:
    """§6.4 — the seeded fixture is unowned, so it is invisible under
    fail-closed ownership; each account gets its own copy instead."""
    owner = str(uuid4())
    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        reconcile_builtin_examples(
            backend, plane, backend.project_anchor
        )  # the unowned server-seeded row
        assert plane.project_config.list_projects_for_owner(owner) == []

        ensure_builtin_example(plane, backend.project_anchor, owner)

        owned = plane.project_config.list_projects_for_owner(owner)
        assert len(owned) == 1
        # The clone keeps the example's own codename — `free_codename`
        # uniquifies per OWNER and the seeded row is unowned, so nothing
        # collides. Delete-protection keys on ownership rather than on the
        # codename precisely so this owned copy stays deletable.
        assert owned[0].codename == LAS_PALMAS_CODENAME
        assert owned[0].owner_id == owner
        # ...and the server's own row is still there, still unowned, still
        # the one the guard protects.
        unowned = [
            p for p in plane.project_config.list_projects() if p.owner_id is None
        ]
        assert [p.codename for p in unowned] == [LAS_PALMAS_CODENAME]
        draft = plane.project_config.get_draft(owned[0].id)
        assert draft is not None
        assert draft["codename"] == owned[0].codename
        assert ProjectConfig.model_validate(draft) == las_palmas_template()


def test_ensure_is_idempotent_and_per_owner(tmp_path: Path) -> None:
    first, second = str(uuid4()), str(uuid4())
    with (
        duckdb_backend(tmp_path) as backend,
        closing(make_control_plane(tmp_path)) as plane,
    ):
        ensure_builtin_example(plane, backend.project_anchor, first)
        ensure_builtin_example(
            plane, backend.project_anchor, first
        )  # a retry, not a second example
        assert len(plane.project_config.list_projects_for_owner(first)) == 1

        ensure_builtin_example(plane, backend.project_anchor, second)
        assert len(plane.project_config.list_projects_for_owner(second)) == 1
        # One account's copy is not the other's.
        assert (
            plane.project_config.list_projects_for_owner(first)[0].id
            != plane.project_config.list_projects_for_owner(second)[0].id
        )
