"""How a comparison ends when its runs do not simply succeed."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api import snapshot_comparison
from ghsci.api.snapshot_comparison import SnapshotComparisons
from ghsci.storage.ids import ProjectId
from tests._support.control_plane import control_plane
from tests.unit.api.test_snapshot_reruns_settle import _World

pytestmark = pytest.mark.unit


class _Pair(_World):
    """A project with two snapshots, compared in a run of each."""

    def __init__(self, plane: Any, tmp_path: Path) -> None:
        super().__init__(plane, tmp_path)
        self.comparisons = SnapshotComparisons(self.reruns)
        self.newer = uuid4()
        self.manifest.with_name(f"{self.newer}.json").write_text(
            json.dumps({"files": []})
        )
        self.runs = {
            side: self._run(snapshot)
            for side, snapshot in (("older", self.snapshot), ("newer", self.newer))
        }
        self.workflows: dict[str, Any] = {}

    def _run(self, snapshot: Any) -> str:
        pid = ProjectId(uuid4())
        self.plane.project_config.create_rerun(
            pid,
            name="A",
            codename=f"rerun-{pid.hex}",
            config={},
            owner_id=None,
            source_id=self.source,
            snapshot_id=str(snapshot),
            comparison=f"{self.snapshot}_{self.newer}",
        )
        return str(pid)

    def state(self) -> Any:
        """What was recorded of it, whatever is still under way."""
        path = self.manifest.parent / "comparisons"
        found = list(path.glob("*.json"))
        return json.loads(found[0].read_text())["state"] if found else None


@pytest.fixture
def pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Pair]:
    with control_plane("sqlite", tmp_path) as plane:
        pair = _Pair(plane, tmp_path)
        monkeypatch.setattr(
            snapshot_comparison,
            "latest_workflow",
            lambda _plane, run: next(
                (
                    SimpleNamespace(status=pair.workflows[side], error="no such file")
                    for side, pid in pair.runs.items()
                    if pid == str(run.project.id) and side in pair.workflows
                ),
                None,
            ),
        )
        yield pair


@pytest.mark.parametrize(
    ("older", "newer", "recorded", "dropped"),
    [
        ("succeeded", "running", None, False),
        ("failed", "running", "failed", True),
        ("cancelled", "running", None, True),
        ("succeeded", "cancelled", None, True),
    ],
)
def test_the_two_runs_end_together(
    pair: _Pair, older: str, newer: str, recorded: str | None, dropped: bool
) -> None:
    pair.workflows = {"older": older, "newer": newer}
    pair.comparisons.settle()
    state = pair.state()
    assert (state and state["status"]) == recorded
    if recorded:
        assert state["error"] == "no such file"
    assert sorted(pair.deletions.asked) == (
        sorted(pair.runs.values()) if dropped else []
    )


def test_a_plain_rerun_does_not_settle_a_comparisons_runs(pair: _Pair) -> None:
    pair.workflows = {"older": "failed", "newer": "failed"}
    pair.reruns.settle()
    assert pair.deletions.asked == []


def test_runs_that_never_began_are_dropped_in_time(pair: _Pair) -> None:
    pair.workflows = {"older": "succeeded"}
    pair.comparisons.settle()
    assert pair.deletions.asked == []
    pair.plane.project_config._con.execute(  # noqa: SLF001
        "UPDATE projects SET created_at = ? WHERE id = ?",
        ((datetime.now(UTC) - timedelta(hours=1)).isoformat(), pair.runs["newer"]),
    )
    pair.comparisons.settle()
    assert sorted(pair.deletions.asked) == sorted(pair.runs.values())
    assert pair.state() is None


def test_a_comparison_whose_snapshot_is_gone_is_dropped(pair: _Pair) -> None:
    pair.manifest.unlink()
    pair.comparisons.settle()
    assert sorted(pair.deletions.asked) == sorted(pair.runs.values())


@pytest.mark.parametrize("versions", [("a", "b"), ("b", "b")])
def test_software_updated_between_the_runs_is_said(
    pair: _Pair, monkeypatch: pytest.MonkeyPatch, versions: tuple[str, str]
) -> None:
    """Two versions, or one newer than the published results the older is held
    against: neither is a comparison."""
    pair.workflows = {"older": "succeeded", "newer": "succeeded"}
    only_older = versions == ("b", "b")
    if only_older:
        (newer,) = (
            run
            for run in pair.plane.project_config.list_reruns()
            if str(run.project.id) == pair.runs["newer"]
        )
        pair.plane.project_config.delete_project_if_present(newer.project.id)
    monkeypatch.setattr(
        snapshot_comparison._Pair,  # noqa: SLF001
        "of",
        classmethod(
            lambda *_: SimpleNamespace(newer_needed=lambda version: version != ["a"])
        ),
    )
    monkeypatch.setattr(
        snapshot_comparison, "code_versions", lambda description: [description]
    )
    monkeypatch.setattr(
        type(pair.reruns),
        "results",
        lambda _self, run: SimpleNamespace(
            description=versions[str(run.project.id) == pair.runs["newer"]]
        ),
    )
    older = json.loads(pair.manifest.read_text())
    for snapshot in (pair.snapshot, pair.newer):
        path = pair.manifest.with_name(f"{snapshot}.json")
        path.write_text(json.dumps(older | {"id": str(snapshot)}))
    pair.comparisons.settle()
    assert "updated" in pair.state()["error"]
