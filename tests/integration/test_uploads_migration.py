"""Tier 4 — the uploads cutover (§6.1a), including what it must NOT lose.

``python -m ghsci.auth.migrate_uploads`` is a one-shot, irreversible-in-practice
operation run inside a maintenance window against real user data, so the
interesting assertions are about the cases that are easy to miss:

- a file referenced only by an immutable **snapshot**. The cutover rewrites
  drafts and cannot rewrite snapshots, so a draft-only inventory would copy
  that file nowhere, catalogue it nowhere, and then quarantine it as
  unreferenced — silently breaking every historical snapshot that names it.
- a project with **no owner**, which cannot be attributed and must fail the
  run loudly rather than guess.
- **re-running** it, which a real cutover does at least once (dry-run, then
  real, then again after fixing an unresolved path).

The happy path is asserted too, but it is the least likely thing to be wrong.
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest

from ghsci.auth.migrate_uploads import QUARANTINE_DIRNAME, migrate
from ghsci.settings import (
    CountryReference,
    CRSReference,
    DeploymentConfig,
    RegionFromFile,
)
from ghsci.storage.manager import StorageManager
from ghsci.testing.factories import make_population_source, make_project_config
from ghsci.uploads import user_uploads_root

pytestmark = pytest.mark.integration

ALICE = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def deployment(tmp_path: Path) -> DeploymentConfig:
    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    return DeploymentConfig(storage={"data_dir": data, "uploads_dir": data / "uploads"})


@pytest.fixture
def manager(deployment: DeploymentConfig):  # type: ignore[no-untyped-def]
    instance = StorageManager(deployment=deployment)
    backend = instance.open_global_backend()
    try:
        yield instance
    finally:
        instance.close_control_plane()
        close = getattr(backend, "close", None)
        if callable(close):
            close()


def _flat(deployment: DeploymentConfig, name: str) -> Path:
    path = Path(deployment.storage.uploads_dir) / name
    path.write_bytes(f"payload-{name}".encode())
    return path


def _config(path: Path):  # type: ignore[no-untyped-def]
    return make_project_config(
        name="Turin",
        codename="turin",
        region=RegionFromFile(path=str(path)),
        metric_crs=CRSReference(id="EPSG:32632"),
        country=CountryReference(code="IT"),
        population=make_population_source(preset="ghs_pop_2023a", params={}),
    )


def _project(
    manager: StorageManager, path: Path, *, owner: str | None = ALICE
) -> uuid.UUID:
    project_id = uuid.uuid4()
    manager.open_global_backend().project_config.save_draft(
        project_id,
        name="Turin",
        codename=f"turin-{project_id.hex[:6]}",
        config=_config(path).model_dump(mode="json"),
        create_if_absent=True,
        owner_id=owner,
    )
    return project_id


def _owner_root(deployment: DeploymentConfig, owner: str = ALICE) -> Path:
    return Path(user_uploads_root(deployment.storage.uploads_dir, owner))


def _mappings(manager: StorageManager, project_id: uuid.UUID, owner: str = ALICE):  # type: ignore[no-untyped-def]
    return manager.open_control_plane().isolation.legacy_mappings_for_project(
        str(project_id), owner
    )


# --- the happy path --------------------------------------------------


def test_a_referenced_upload_is_copied_and_the_draft_rewritten(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    boundary = _flat(deployment, "boundary.gpkg")
    project_id = _project(manager, boundary)

    report = migrate(deployment)

    assert report.ok, report.render()
    assert (_owner_root(deployment) / "boundary.gpkg").exists()
    # Copied during the passes, then RETIRED by the final sweep — never
    # deleted. The flat root has to end up empty or `ghsci.auth.activate`
    # refuses the cutover, but the original stays recoverable in quarantine.
    assert not boundary.exists()
    quarantined = Path(deployment.storage.data_dir) / QUARANTINE_DIRNAME
    assert (quarantined / "boundary.gpkg").exists()
    assert report.superseded == [str(boundary)]
    draft = manager.open_global_backend().project_config.get_draft(project_id)
    assert draft is not None
    assert str(_owner_root(deployment)) in draft["region"]["path"]


def test_a_dry_run_changes_nothing(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """How the cutover is rehearsed against a copy of production data."""

    boundary = _flat(deployment, "boundary.gpkg")
    project_id = _project(manager, boundary)

    report = migrate(deployment, dry_run=True)

    assert report.copied and report.ok
    assert not (_owner_root(deployment) / "boundary.gpkg").exists()
    assert _mappings(manager, project_id) == []


def test_re_running_is_idempotent(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """A real cutover runs this more than once — dry-run, real, and again after
    fixing whatever the first pass could not attribute."""

    boundary = _flat(deployment, "boundary.gpkg")
    project_id = _project(manager, boundary)
    migrate(deployment)

    second = migrate(deployment)

    assert second.ok
    assert second.copied == []
    # Upserted by (project, canonical path), not duplicated.
    assert len(_mappings(manager, project_id)) == 1


# --- the case a draft-only inventory loses ---------------------------


def test_a_file_referenced_only_by_a_snapshot_survives(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """The headline case.

    The draft has moved on to a new boundary; the old one is named only by a
    pinned snapshot, which the cutover cannot rewrite. It must still be copied
    and catalogued — otherwise it is quarantined as unreferenced and every
    historical snapshot naming it is broken, which is exactly what the catalog
    exists to prevent.
    """

    old = _flat(deployment, "old-boundary.gpkg")
    new = _flat(deployment, "new-boundary.gpkg")
    project_id = _project(manager, old)
    backend = manager.open_global_backend()
    backend.project_config.create_snapshot(
        project_id, _config(old), source="api", code_version="test/0.1.0"
    )
    # The draft moves on; only the snapshot still names `old`.
    backend.project_config.save_draft(
        project_id,
        name="Turin",
        codename=f"turin-{project_id.hex[:6]}",
        config=_config(new).model_dump(mode="json"),
    )

    report = migrate(deployment)

    assert report.ok, report.render()
    assert (_owner_root(deployment) / "old-boundary.gpkg").exists()
    assert str(old) not in report.quarantined
    catalogued = {m.canonical_path for m in _mappings(manager, project_id)}
    assert str(old.resolve()) in catalogued


def test_an_unreferenced_file_is_quarantined(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """Outside every worker allowlist, rather than left where a resolver might
    one day be talked into reading it."""

    _project(manager, _flat(deployment, "boundary.gpkg"))
    orphan = _flat(deployment, "nobody-references-this.gpkg")

    report = migrate(deployment)

    assert str(orphan) in report.quarantined
    assert not orphan.exists()
    quarantine = Path(deployment.storage.uploads_dir).parent / QUARANTINE_DIRNAME
    assert (quarantine / orphan.name).exists()


# --- refusals --------------------------------------------------------


def test_an_unowned_project_fails_the_run(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """Ownership cannot be guessed, and a wrong guess is a cross-user read.
    Adopting every project is a precondition of the cutover (§7.1)."""

    boundary = _flat(deployment, "boundary.gpkg")
    _project(manager, boundary, owner=None)

    report = migrate(deployment)

    assert not report.ok
    assert str(boundary) in report.unresolved


def test_a_missing_referenced_file_is_reported_not_skipped(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    boundary = _flat(deployment, "boundary.gpkg")
    _project(manager, boundary)
    boundary.unlink()

    report = migrate(deployment)

    assert not report.ok
    assert str(boundary) in report.unresolved


# --- the flat root must actually end up EMPTY ------------------------


def _flat_files(deployment: DeploymentConfig) -> list[str]:
    """Exactly what `ghsci.auth.activate._check_uploads_migrated` counts."""
    root = Path(deployment.storage.uploads_dir)
    return sorted(e.name for e in root.iterdir() if e.is_file())


def test_the_flat_root_is_empty_afterwards(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """`activate` refuses while any regular file remains at the top level."""

    _project(manager, _flat(deployment, "boundary.gpkg"))
    _flat(deployment, "orphan.geojson")

    report = migrate(deployment)

    assert report.ok, report.render()
    assert _flat_files(deployment) == []


def test_an_original_left_by_an_earlier_run_is_retired_not_skipped_forever(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """The production failure: `activate` refusing with "1 file(s) still in the
    flat root" that no number of re-runs could clear.

    The earlier run copied the file to its owner root and left the original
    behind. The next run saw the destination already present, reported it as
    "already in place", and the sweep skipped the original because it was
    referenced — so it was exempt from copying AND from quarantining.
    """

    boundary = _flat(deployment, "boundary.gpkg")
    _project(manager, boundary)
    # Simulate what the earlier run left: destination present, original intact.
    owner_root = _owner_root(deployment)
    owner_root.mkdir(parents=True, exist_ok=True)
    shutil.copy2(boundary, owner_root / "boundary.gpkg")
    assert boundary.exists()

    report = migrate(deployment)

    assert report.ok, report.render()
    assert report.copied == []
    assert report.skipped_existing  # recognised as already migrated...
    assert _flat_files(deployment) == []  # ...and the original still retired
    assert (owner_root / "boundary.gpkg").exists()


def test_a_dry_run_retires_nothing(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    boundary = _flat(deployment, "boundary.gpkg")
    _project(manager, boundary)
    _flat(deployment, "orphan.geojson")

    report = migrate(deployment, dry_run=True)

    assert report.superseded == [str(boundary)]
    assert _flat_files(deployment) == ["boundary.gpkg", "orphan.geojson"]
    assert not (Path(deployment.storage.data_dir) / QUARANTINE_DIRNAME).exists()


def test_retiring_never_overwrites_an_existing_quarantined_file(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """Quarantine is the only remaining copy of what it holds, so a basename
    collision must not silently destroy the earlier one."""

    quarantined = Path(deployment.storage.data_dir) / QUARANTINE_DIRNAME
    quarantined.mkdir(parents=True, exist_ok=True)
    (quarantined / "orphan.geojson").write_bytes(b"the-earlier-one")
    _flat(deployment, "orphan.geojson")

    migrate(deployment)

    assert (quarantined / "orphan.geojson").read_bytes() == b"the-earlier-one"
    survivors = sorted(p.name for p in quarantined.iterdir())
    assert len(survivors) == 2, survivors
