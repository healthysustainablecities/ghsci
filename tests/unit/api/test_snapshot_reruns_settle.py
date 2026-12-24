"""What a restart finds of a re-run: nothing is left behind or lost."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from ghsci.api.city_snapshots import snapshots_dir
from ghsci.api.errors import SnapshotUnusableError
from ghsci.api.snapshot_rerun import SnapshotReruns, rerun_state
from ghsci.storage.ids import ProjectId
from tests._support.control_plane import control_plane

pytestmark = pytest.mark.unit


class _Deletions:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def request_deletion(self, project_id: str) -> None:
        self.asked.append(project_id)


class _World:
    def __init__(self, plane: Any, tmp_path: Path) -> None:
        self.plane = plane
        self.artifacts = tmp_path / "artifacts"
        self.deletions = _Deletions()
        self.reruns = SnapshotReruns(
            plane=plane,
            deletions=self.deletions,  # type: ignore[arg-type]
            artifacts_dir=lambda pid: self.artifacts / str(pid),
            open_project_backend=lambda _pid: None,
            create_run=lambda _request: None,
            cancel_run=lambda _id: True,
        )
        self.source = ProjectId(uuid4())
        self.snapshot = uuid4()
        plane.project_config.save_draft(
            self.source,
            name="A",
            codename="a",
            config={"codename": "a"},
            create_if_absent=True,
        )
        store = snapshots_dir(self.artifacts / str(self.source))
        (store / "sha256").mkdir(parents=True)
        self.manifest = store / f"{self.snapshot}.json"
        self.manifest.write_text(json.dumps({"files": []}))

    def hidden(self, *, age: timedelta = timedelta()) -> str:
        pid = ProjectId(uuid4())
        self.plane.project_config.create_rerun(
            pid,
            name="A",
            codename=f"rerun-{pid.hex}",
            config={},
            owner_id=None,
            source_id=self.source,
            snapshot_id=str(self.snapshot),
        )
        self.plane.project_config._con.execute(  # noqa: SLF001
            "UPDATE projects SET created_at = ? WHERE id = ?",
            ((datetime.now(UTC) - age).isoformat(), str(pid)),
        )
        return str(pid)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[_World]:
    with control_plane("sqlite", tmp_path) as plane:
        yield _World(plane, tmp_path)


def test_one_being_started_is_left_alone_and_an_abandoned_one_dropped(
    world: _World,
) -> None:
    starting = world.hidden()
    world.reruns.settle()
    assert world.deletions.asked == []
    state = rerun_state(
        world.plane,
        world.source,
        UUID(str(world.snapshot)),
        world.artifacts / str(world.source),
    )
    assert state is not None and state.status == "running"

    world.plane.project_config.delete_project_if_present(ProjectId(UUID(starting)))
    abandoned = world.hidden(age=timedelta(hours=1))
    world.reruns.settle()
    assert world.deletions.asked == [abandoned]


def test_one_whose_snapshot_or_project_is_gone_is_dropped(world: _World) -> None:
    hidden = world.hidden()
    world.manifest.unlink()
    world.reruns.settle()
    assert world.deletions.asked == [hidden]

    world.manifest.write_text(json.dumps({"files": []}))
    world.plane.project_config.delete_project_if_present(world.source)
    world.reruns.settle()
    assert world.deletions.asked == [hidden, hidden]


def test_settings_this_version_cannot_read_are_refused_with_the_reason(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = {"config": {"name": "A", "retired_setting": "/srv/secret/path"}}
    world.manifest.write_text(
        json.dumps({"id": str(world.snapshot), "files": [], "settings": settings})
    )
    monkeypatch.setattr(
        "ghsci.api.snapshot_rerun.kept_settings",
        lambda manifest, **_: dict(manifest["settings"]["config"]),
    )
    with pytest.raises(SnapshotUnusableError, match="retired_setting") as refused:
        world.reruns.start(world.source, world.snapshot, by="me")
    assert "/srv/secret" not in str(refused.value)
    (hidden,) = world.plane.project_config.list_reruns()
    assert world.deletions.asked == [str(hidden.project.id)]
