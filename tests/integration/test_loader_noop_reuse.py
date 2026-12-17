"""True loader reuse: an identical re-apply performs zero canonical writes.

Before the durable output manifest, ``reused=True`` still re-ran the whole
data path and ``apply_curated_write_batch`` retired + reinserted every
observation and relationship with fresh uuid4 ids on each re-apply. These
tests pin the replacement contract:

- an identical re-apply rehydrates from the manifest — observation and
  relationship ids are UNCHANGED (zero canonical writes);
- downstream loaders still receive working upstream results (the derived
  chain re-applies end-to-end);
- a stale manifest (canonical drift after the original run) falls back to
  the full recompute path instead of serving wrong state.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_population_source, make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.progress import plane_progress
from tests._support.real_chain import (
    build_real_orchestrator,
    seed_real_chain_backend,
    write_population_raster,
)

_BBOX = (0.0, 0.0, 0.2, 0.2)
_RASTER_KWARGS = {"shape": (20, 20), "origin": (0.0, 1.0), "pixel": 0.05}


@pytest.fixture
def backends(
    tmp_path: Path, plane: SqliteControlPlane
) -> Iterator[tuple[Any, Any, ProjectId, SqliteControlPlane]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        yield global_backend, project_backend, project_id, plane


def _orchestrator(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    scratch: str,
    code_version: str = "test",
) -> Any:
    global_backend, project_backend, project_id, plane = backends
    config = make_project_config(
        name="noop reuse",
        codename="noop-reuse",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )
    seed_project(plane.project_config, project_id, config)
    snap = plane.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)
    return build_real_orchestrator(
        global_backend=plane_progress(plane, project_id),
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster,
        scratch_dir=tmp_path / scratch,
        bbox=_BBOX,
        with_indicator=False,
        code_version=code_version,
    )


def _canonical_ids(project_backend: Any) -> dict[str, list[str]]:
    con = project_backend._con
    obs = [
        str(r[0])
        for r in con.execute(
            "SELECT id FROM curated.observation WHERE is_current = TRUE ORDER BY id"
        ).fetchall()
    ]
    rels = [
        str(r[0])
        for r in con.execute(
            "SELECT id FROM curated.feature_relationship "
            "WHERE is_current = TRUE ORDER BY id"
        ).fetchall()
    ]
    feats = [
        str(r[0])
        for r in con.execute(
            "SELECT id FROM curated.feature WHERE is_current = TRUE ORDER BY id"
        ).fetchall()
    ]
    return {"observations": obs, "relationships": rels, "features": feats}


def _count_applies(project_backend: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record every write the loaders make. The no-op path makes none, which
    is a direct proof of reuse, independent of whether a re-derive would have
    kept the same ids."""
    applies: list[Any] = []
    apply = project_backend.apply_curated_write_batch

    def counted(batch: Any) -> Any:
        applies.append(batch)
        return apply(batch)

    monkeypatch.setattr(project_backend, "apply_curated_write_batch", counted)
    return applies


@pytest.mark.integration
def test_identical_reapply_is_a_true_noop(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_backend, project_backend, _, _ = backends
    applies = _count_applies(project_backend, monkeypatch)

    first = _orchestrator(backends, tmp_path, "scratch-1").run()
    assert first.status == "succeeded"
    before = _canonical_ids(project_backend)
    assert before["observations"], "fixture must produce observations"
    assert before["relationships"], "fixture must produce relationships"

    second = _orchestrator(backends, tmp_path, "scratch-2").run()
    assert second.status == "succeeded"
    after = _canonical_ids(project_backend)

    # THE gate: identical re-apply leaves every canonical id untouched.
    # And no write after the first run's two: both loaders took the no-op path.
    assert after == before
    assert len(applies) == 2


@pytest.mark.integration
def test_reapply_after_a_deploy_that_left_prep_code_alone_is_a_noop(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deploy changes the commit every run records. When it touched no prep
    code and no geometry library, the loaders' outputs cannot have changed, so
    the re-apply must still be a true no-op rather than a full rewrite."""
    _, project_backend, _, _ = backends
    applies = _count_applies(project_backend, monkeypatch)

    first = _orchestrator(backends, tmp_path, "scratch-1", "aaaaaaa/0.1.0").run()
    assert first.status == "succeeded"
    before = _canonical_ids(project_backend)

    second = _orchestrator(backends, tmp_path, "scratch-2", "bbbbbbb/0.1.0").run()
    assert second.status == "succeeded"
    assert _canonical_ids(project_backend) == before
    assert len(applies) == 2


@pytest.mark.integration
def test_prep_code_change_recomputes(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other half: once the loaders' code identity moves, the re-apply
    must take the full path, writing again."""
    from ghsci.loaders import _ingestion

    _, project_backend, _, _ = backends
    applies = _count_applies(project_backend, monkeypatch)
    first = _orchestrator(backends, tmp_path, "scratch-1").run()
    assert first.status == "succeeded"
    assert len(applies) == 2

    monkeypatch.setattr(_ingestion, "loader_code_version", lambda cls: "edited")
    second = _orchestrator(backends, tmp_path, "scratch-2").run()
    assert second.status == "succeeded"
    assert len(applies) == 4


@pytest.mark.integration
def test_corrupt_manifest_falls_back_to_full_recompute(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane], tmp_path: Path
) -> None:
    """A manifest that fails validation must NEVER be trusted: the re-apply
    takes the full recompute path and still reaches the correct end state."""
    global_backend, project_backend, _, _ = backends

    first = _orchestrator(backends, tmp_path, "scratch-1").run()
    assert first.status == "succeeded"
    before = _canonical_ids(project_backend)

    # Corrupt every stored digest — validation must reject them all.
    project_backend._con.execute(
        "UPDATE catalog.loader_output_manifest "
        'SET feature_digests_json = \'{"grid_cell": "0|corrupt"}\''
    )

    second = _orchestrator(backends, tmp_path, "scratch-2").run()
    assert second.status == "succeeded"
    after = _canonical_ids(project_backend)

    # Full path ran: it recorded a fresh manifest over the one it could not
    # trust. The data is identical, so the apply kept every row rather than
    # re-issuing it, and the end state is exactly the original.
    manifests = project_backend._con.execute(
        "SELECT feature_digests_json FROM catalog.loader_output_manifest"
    ).fetchall()
    assert manifests
    assert all("corrupt" not in str(row[0]) for row in manifests)
    assert after == before


@pytest.mark.integration
def test_a_reused_loader_reads_its_rows_only_when_a_consumer_asks(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reusing a loader used to list every row it had written (a city's grid and
    its population), whether or not anything downstream was going to read them.
    Now they are read on a consumer's first access: an identical re-apply, where
    every consumer is reused too, reads none; a consumer that does derive gets
    the same rows."""
    from ghsci.loaders import _ingestion
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader
    from ghsci.loaders.runner import LoaderRunner

    _, project_backend, _, _ = backends
    assert _orchestrator(backends, tmp_path, "scratch-1").run().status == "succeeded"
    before = _canonical_ids(project_backend)

    listed: list[tuple[str, str | None]] = []
    features, observations = project_backend.feature, project_backend.observation
    list_features = features.list_current_features
    list_observations = observations.list_current_observations

    def features_listed(**kwargs: Any) -> Any:
        listed.append(("features", kwargs.get("feature_type_slug")))
        return list_features(**kwargs)

    def observations_listed(**kwargs: Any) -> Any:
        listed.append(("observations", kwargs.get("feature_type_slug")))
        return list_observations(**kwargs)

    monkeypatch.setattr(features, "list_current_features", features_listed)
    monkeypatch.setattr(observations, "list_current_observations", observations_listed)

    # A batch of at most this many features is still rebuilt at once, for the
    # region's helpers; this fixture's 16 cells would be too. Off, so that any
    # read here is the lazy path reading early.
    cap = LoaderRunner._BATCH_REHYDRATE_MAX_FEATURES
    monkeypatch.setattr(LoaderRunner, "_BATCH_REHYDRATE_MAX_FEATURES", 0)
    second = _orchestrator(backends, tmp_path, "scratch-2")
    listed.clear()  # provisioning reads the walkability benchmark
    assert second.run().status == "succeeded"
    assert listed == [], "both loaders reused, so nothing downstream read a row"
    monkeypatch.setattr(LoaderRunner, "_BATCH_REHYDRATE_MAX_FEATURES", cap)

    # The grid derives again; the region it reads from is reused.
    code_version = _ingestion.loader_code_version
    monkeypatch.setattr(
        _ingestion,
        "loader_code_version",
        lambda cls: "edited" if cls is RasterGridLoader else code_version(cls),
    )
    assert _orchestrator(backends, tmp_path, "scratch-3").run().status == "succeeded"
    assert ("features", "region") in listed
    assert _canonical_ids(project_backend) == before
