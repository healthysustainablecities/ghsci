"""Two control-plane safety rules, each failing before its fix."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api.deletion_service import ProjectDeletionService
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import UnknownProjectError
from ghsci.storage.sqlite.backend import SqliteControlPlane


class _NoProjectTier:
    project_lifecycle = None

    @contextmanager
    def exclusive_project_files(self, project_id: Any) -> Any:
        yield

    def delete_project_records_if_present(self, project_id: Any) -> bool:
        return False

    def remove_project_storage_if_present(self, project_id: Any) -> None:
        return None

    def remove_project_directory_if_present(self, project_id: Any) -> None:
        return None

    def verify_project_absent(self, project_id: Any) -> list[str]:
        return []


@pytest.fixture
def plane(tmp_path: Path) -> Any:
    control_plane = SqliteControlPlane(tmp_path / "global.sqlite")
    yield control_plane
    control_plane.close()


def _create(plane: Any, project_id: ProjectId, owner: str) -> None:
    plane.project_config.save_draft(
        project_id,
        name="City",
        codename="city",
        config={},
        create_if_absent=True,
        owner_id=owner,
    )


def test_a_project_id_created_again_can_be_deleted_again(plane: Any) -> None:
    service = ProjectDeletionService(
        backend=_NoProjectTier(),  # type: ignore[arg-type]
        control_plane=plane,
        boot_id="boot",
    )
    project_id = ProjectId(uuid4())
    _create(plane, project_id, "u1")
    first = service.run_to_completion(str(project_id))
    assert first.stage == "done"
    # A repeated request for a project that stays deleted answers the same one.
    assert service.request_deletion(str(project_id)).id == first.id

    _create(plane, project_id, "u1")
    second = service.run_to_completion(str(project_id))

    assert second.id != first.id
    assert second.stage == "done"
    assert not plane.project_config.exists_unfiltered(project_id)


def test_a_draft_save_never_takes_another_owners_project(plane: Any) -> None:
    project_id = ProjectId(uuid4())
    _create(plane, project_id, "owner-a")

    with pytest.raises(UnknownProjectError):
        _create(plane, project_id, "owner-b")

    assert plane.project_config.get_project(project_id).owner_id == "owner-a"
