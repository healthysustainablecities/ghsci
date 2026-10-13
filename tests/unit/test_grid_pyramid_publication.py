"""The publisher builds the grid block pyramid whatever else it publishes.

The pyramid is what dynamic overview tiles read, and dynamic tiles are the path
a deployment without PMTiles depends on — so the build must not sit behind the
archive and artifact-root switches the tile builds sit behind, and the run must
not report terminal status while it still writes.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from ghsci.orchestration.publication import RunArtifactPublisher, ServingArtifactConfig

pytestmark = pytest.mark.unit


def test_the_pyramid_builds_without_archives_and_is_joined(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    release = threading.Event()
    built: list[Any] = []

    def _ensure(project_backend: Any) -> None:
        started.set()
        release.wait(timeout=5)
        built.append(project_backend)

    monkeypatch.setattr("ghsci.spatial.grid_pyramid.ensure_grid_pyramid", _ensure)
    project = object()
    publisher = RunArtifactPublisher(
        project_backend=project,
        artifact_root=None,
        config=ServingArtifactConfig(pmtiles_enabled=False),
    )

    publisher.start_overlapped(run_id="run", has_loaders=True)
    assert started.wait(timeout=5)
    assert built == []  # overlapped: still running when start_overlapped returns
    release.set()
    publisher.join_overlapped()

    assert built == [project]


def test_a_failed_pyramid_build_never_fails_the_run(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _ensure(project_backend: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("ghsci.spatial.grid_pyramid.ensure_grid_pyramid", _ensure)
    publisher = RunArtifactPublisher(
        project_backend=object(),
        artifact_root=None,
        config=ServingArtifactConfig(),
    )

    publisher.start_overlapped(run_id="run", has_loaders=False)
    publisher.join_overlapped()

    assert any(
        getattr(r, "event", None) == "grid_pyramid_failed" for r in caplog.records
    )
