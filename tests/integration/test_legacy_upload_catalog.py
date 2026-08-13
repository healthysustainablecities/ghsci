"""Tier 4 — §6.1a: the legacy catalog is the ONLY way an old path resolves.

The uploads cutover rewrites every mutable draft. It cannot rewrite a pinned
config **snapshot** — those are immutable audit records — so a workflow that
runs from one still names the pre-cutover flat path, which no longer exists
under the owner's root. Without the catalog that workflow fails on a path
error; with a catalog consulted too loosely, one user's historical path
resolves for another.

So the claims are symmetric, and the second matters more than the first:

1. an exact owner+project hit translates the path to the migrated copy;
2. nothing else does — not another owner's mapping, not another project's, not
   a path that merely sits under the old root, and not a stale mapping left by
   a deleted project whose id was reused.

Also covers the two lifecycle operations that keep claim 2 true over time:
project deletion and the online factory reset both remove these records.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ghsci.settings import CountryReference, CRSReference, RegionFromFile
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.isolation import LegacyUploadMapping
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing.factories import make_population_source, make_project_config
from ghsci.uploads import rewrite_legacy_upload_paths
from ghsci.workflow.phase_thunks import _config_for, _legacy_upload_aliases

pytestmark = pytest.mark.integration

NOW = datetime(2026, 8, 9, 12, 0, tzinfo=UTC)
ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"

LEGACY = "/data/uploads/boundary.gpkg"
MIGRATED = f"/data/uploads/u/{ALICE}/boundary.gpkg"


@pytest.fixture
def plane(tmp_path: Path):  # type: ignore[no-untyped-def]
    instance = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        yield instance
    finally:
        instance.close()


class _Workflow:
    """The two fields the alias lookup reads off a workflow row."""

    def __init__(self, created_by: str | None) -> None:
        self.id = "wf-1"
        self.created_by = created_by


def _project(plane: SqliteControlPlane, owner: str | None = ALICE) -> str:
    project_id = str(uuid.uuid4())
    plane.project_config.save_draft(
        project_id,
        name="Turin",
        codename="turin",
        config={},
        create_if_absent=True,
        owner_id=owner,
    )
    return project_id


def _map(plane: SqliteControlPlane, project_id: str, owner: str) -> None:
    plane.isolation.record_legacy_mapping(
        LegacyUploadMapping(
            id=str(uuid.uuid4()),
            project_id=project_id,
            owner_id=owner,
            canonical_path=LEGACY,
            resolved_path=MIGRATED,
            created_at=NOW,
        )
    )


# --- the rewrite itself ----------------------------------------------


def test_an_exact_hit_is_translated() -> None:
    config = {"region": {"path": LEGACY}}

    assert rewrite_legacy_upload_paths(config, {LEGACY: MIGRATED}) == 1
    assert config["region"]["path"] == MIGRATED


def test_a_path_with_no_entry_is_left_alone() -> None:
    """Left alone, not rejected here: the sandbox is what refuses it, and it
    must refuse it for exactly the same reason it refuses any outsider."""

    other = "/data/uploads/someone-elses.gpkg"
    config = {"region": {"path": other}}

    assert rewrite_legacy_upload_paths(config, {LEGACY: MIGRATED}) == 0
    assert config["region"]["path"] == other


def test_a_prefix_is_not_a_hit() -> None:
    """ "Under the old uploads root" was true of every user's files, so it is
    not authorization. Only an exact recorded path resolves."""

    config = {"region": {"path": f"{LEGACY}.bak"}}

    assert rewrite_legacy_upload_paths(config, {LEGACY: MIGRATED}) == 0


def test_every_path_field_is_covered() -> None:
    config = {
        "region": {"path": LEGACY},
        "sources": [{"params": {"source_path": LEGACY, "gtfs_path": LEGACY}}],
    }

    assert rewrite_legacy_upload_paths(config, {LEGACY: MIGRATED}) == 3


def test_no_aliases_is_a_no_op() -> None:
    config = {"region": {"path": LEGACY}}

    assert rewrite_legacy_upload_paths(config, {}) == 0
    assert config["region"]["path"] == LEGACY


# --- the owner+project scoping ---------------------------------------


def test_the_owner_sees_their_own_mapping(plane: SqliteControlPlane) -> None:
    project_id = _project(plane)
    _map(plane, project_id, ALICE)

    aliases = _legacy_upload_aliases(plane.isolation, _Workflow(ALICE), project_id)

    assert aliases == {LEGACY: MIGRATED}


def test_another_owner_sees_nothing(plane: SqliteControlPlane) -> None:
    """The headline case: B runs a workflow on a project A's mapping covers.

    Scoped in the QUERY, not filtered afterwards — a mapping is never valid
    merely because the path sits under the old root.
    """

    project_id = _project(plane)
    _map(plane, project_id, ALICE)

    assert _legacy_upload_aliases(plane.isolation, _Workflow(BOB), project_id) == {}


def test_another_project_sees_nothing(plane: SqliteControlPlane) -> None:
    """Same owner, different project. Ownership alone is not the key: the
    mapping records what THIS project referenced."""

    mapped = _project(plane)
    other = _project(plane)
    _map(plane, mapped, ALICE)

    assert _legacy_upload_aliases(plane.isolation, _Workflow(ALICE), other) == {}


def test_pre_cutover_attribution_resolves_nothing(plane: SqliteControlPlane) -> None:
    """``created_by`` carried the literal "workflow"/"api" before §6.2. That is
    not an owner id, and treating it as one would look up a user that does not
    exist rather than failing closed."""

    project_id = _project(plane)
    _map(plane, project_id, ALICE)

    assert (
        _legacy_upload_aliases(plane.isolation, _Workflow("workflow"), project_id) == {}
    )
    assert _legacy_upload_aliases(plane.isolation, _Workflow(None), project_id) == {}


def test_no_catalog_configured_resolves_nothing() -> None:
    """Partial test apps and pre-cutover deployments pass ``None``; that must
    be the pre-catalog behaviour, not a crash."""

    assert _legacy_upload_aliases(None, _Workflow(ALICE), "p1") == {}


def test_a_broken_catalog_does_not_take_the_workflow_down(
    plane: SqliteControlPlane,
) -> None:
    """Fail-open is right HERE and only here: the catalog is a resolver aid,
    and the sandbox — not this lookup — is the authorization control. An empty
    map means the old path is refused, which is the safe direction."""

    class _Broken:
        def legacy_mappings_for_project(self, *_: object) -> list[object]:
            raise RuntimeError("database gone")

    assert _legacy_upload_aliases(_Broken(), _Workflow(ALICE), "p1") == {}


# --- the seam: a pinned snapshot is translated when it is read --------


class _Snapshot:
    def __init__(self, config_json: str) -> None:
        self.config_json = config_json


class _Backend:
    """Just enough backend for ``_config_for``: one pinned snapshot."""

    def __init__(self, config_json: str) -> None:
        self.project_config = self
        self._snapshot = _Snapshot(config_json)

    def get_snapshot(self, _id: object) -> _Snapshot:
        return self._snapshot


class _PinnedWorkflow(_Workflow):
    def __init__(self, created_by: str | None, snapshot_id: str) -> None:
        super().__init__(created_by)
        self.config_snapshot_id = snapshot_id


def _snapshot_json(path: str) -> str:
    """A real, valid snapshot — the whole claim is about what ``_config_for``
    does to one, so a hand-rolled dict that ``ProjectConfig`` would reject
    proves nothing."""

    config = make_project_config(
        name="Turin",
        codename="turin",
        region=RegionFromFile(path=path),
        metric_crs=CRSReference(id="EPSG:32632"),
        country=CountryReference(code="IT"),
        population=make_population_source(preset="ghs_pop_2023a", params={}),
    )
    return config.model_dump_json()


def test_a_pinned_snapshots_legacy_path_is_translated_on_read(
    plane: SqliteControlPlane,
) -> None:
    """The whole point: the cutover rewrote the draft and could not rewrite
    this, so the translation has to happen when the snapshot is read."""

    project_id = _project(plane)
    _map(plane, project_id, ALICE)
    backend = _Backend(_snapshot_json(LEGACY))
    workflow = _PinnedWorkflow(ALICE, str(uuid.uuid4()))

    config = _config_for(
        backend, workflow, ProjectId(uuid.UUID(project_id)), plane.isolation
    )

    assert config.region.path == MIGRATED


def test_another_owners_pinned_snapshot_is_not_translated(
    plane: SqliteControlPlane,
) -> None:
    """B's workflow over a snapshot naming A's historical path gets no
    translation, so the path stays outside B's root and the sandbox refuses
    it — 404-shaped failure rather than a cross-user read."""

    project_id = _project(plane)
    _map(plane, project_id, ALICE)
    backend = _Backend(_snapshot_json(LEGACY))
    workflow = _PinnedWorkflow(BOB, str(uuid.uuid4()))

    config = _config_for(
        backend, workflow, ProjectId(uuid.UUID(project_id)), plane.isolation
    )

    assert config.region.path == LEGACY


# --- lifecycle: the records do not outlive their project --------------


def test_deleting_a_project_removes_its_isolation_records(
    plane: SqliteControlPlane,
) -> None:
    """A mapping that outlived its project is a standing statement that some
    owner may read a path — and project ids are reusable in principle."""

    project_id = _project(plane)
    _map(plane, project_id, ALICE)

    removed = plane.isolation.delete_isolation_records_for_project(project_id)

    assert removed == 1
    assert plane.isolation.legacy_mappings_for_project(project_id, ALICE) == []


def test_a_stale_mapping_cannot_authorize_a_new_project(
    plane: SqliteControlPlane,
) -> None:
    """The reason the cleanup above is not cosmetic."""

    old = _project(plane)
    _map(plane, old, ALICE)
    plane.isolation.delete_isolation_records_for_project(old)

    fresh = _project(plane)

    assert _legacy_upload_aliases(plane.isolation, _Workflow(ALICE), fresh) == {}


def test_the_factory_reset_purges_every_isolation_record(
    plane: SqliteControlPlane,
) -> None:
    """The ONLINE reset keeps ``global.sqlite`` as a file, so these rows need
    an explicit logical purge — the offline reset drops the file instead."""

    first = _project(plane)
    second = _project(plane)
    _map(plane, first, ALICE)
    _map(plane, second, BOB)

    plane.isolation.purge_all_isolation_records()

    assert plane.isolation.legacy_mappings_for_project(first, ALICE) == []
    assert plane.isolation.legacy_mappings_for_project(second, BOB) == []
