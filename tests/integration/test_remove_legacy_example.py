"""Tier 4 — the offline command that removes the pre-template Las Palmas row.

The command deletes a project irreversibly, so what it REFUSES matters more
than what it removes. Identity is the complete registered fixture — codename
and frozen config — never the codename alone: a user's own project called
``las-palmas-example`` is not this row.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.settings.examples import las_palmas_template
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ProjectId
from ghsci.templates.remove_legacy_example import LEGACY_CODENAME, plan


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[DuckdbBackend]:
    b = DuckdbBackend(
        DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
    )
    try:
        yield b
    finally:
        b.close()


def _seed_fixture(
    backend: DuckdbBackend,
    *,
    owner_id: str | None = None,
    codename: str = LEGACY_CODENAME,
    edit: dict[str, object] | None = None,
) -> ProjectId:
    project_id = ProjectId(uuid.uuid4())
    draft = las_palmas_template().model_dump(mode="json", by_alias=True)
    draft["codename"] = codename
    if edit:
        draft.update(edit)
    backend.project_config.save_draft(
        project_id,
        name=draft["name"],
        codename=codename,
        config=draft,
        create_if_absent=True,
        owner_id=owner_id,
    )
    return project_id


@pytest.mark.integration
def test_an_unowned_unedited_fixture_is_planned_for_deletion(
    backend: DuckdbBackend,
) -> None:
    project_id = _seed_fixture(backend)

    report = plan(backend)

    assert report["action"] == "delete"
    assert report["project_id"] == str(project_id)


@pytest.mark.integration
def test_an_absent_fixture_is_a_no_op_rather_than_an_error(
    backend: DuckdbBackend,
) -> None:
    """Idempotent: running it twice, or on a deployment that never seeded, is
    not a failure an operator has to interpret."""

    assert plan(backend)["action"] == "none"


@pytest.mark.integration
def test_an_adopted_fixture_is_refused(backend: DuckdbBackend) -> None:
    """Somebody has made it theirs. Deleting it would be unrecoverable."""

    _seed_fixture(backend, owner_id=str(uuid.uuid4()))

    report = plan(backend)

    assert report["action"] == "refuse"
    assert "adopted" in report["reason"]


@pytest.mark.integration
def test_a_materially_edited_fixture_is_refused(backend: DuckdbBackend) -> None:
    """Codename alone is not identity. A row someone has reconfigured is their
    work, whatever it is called."""

    _seed_fixture(backend, edit={"year": 1999})

    report = plan(backend)

    assert report["action"] == "refuse"
    assert "edited" in report["reason"]


@pytest.mark.integration
def test_a_users_own_project_sharing_the_name_is_not_the_fixture(
    backend: DuckdbBackend,
) -> None:
    """Owner-scoped codenames make this reachable: a user may legitimately hold
    `las-palmas-example`, and it is not the seeded row."""

    _seed_fixture(backend, owner_id=str(uuid.uuid4()))
    report = plan(backend)

    assert report["action"] == "refuse"


@pytest.mark.integration
def test_a_renamed_display_name_still_counts_as_the_fixture(
    backend: DuckdbBackend,
) -> None:
    """Name is identity, not content. A fixture whose display name someone
    edited is still the fixture — refusing on that would strand it forever."""

    _seed_fixture(backend, edit={"name": "Las Palmas (old)"})

    assert plan(backend)["action"] == "delete"


@pytest.mark.integration
def test_several_rows_sharing_the_codename_are_refused(
    backend: DuckdbBackend,
) -> None:
    """Impossible under the old global UNIQUE, reachable under owner scoping.
    Which one to delete is not a decision to make silently."""

    _seed_fixture(backend)
    _seed_fixture(backend, owner_id=str(uuid.uuid4()))

    report = plan(backend)

    assert report["action"] == "refuse"
    assert "share the legacy codename" in report["reason"]
