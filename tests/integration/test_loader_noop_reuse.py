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
from ghsci.testing import make_population_source, make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.real_chain import (
    build_real_orchestrator,
    seed_real_chain_backend,
    write_population_raster,
)

_BBOX = (0.0, 0.0, 0.2, 0.2)
_RASTER_KWARGS = {"shape": (20, 20), "origin": (0.0, 1.0), "pixel": 0.05}


@pytest.fixture
def backends(tmp_path: Path) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        yield global_backend, project_backend, project_id


def _orchestrator(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path, scratch: str
) -> Any:
    global_backend, project_backend, project_id = backends
    config = make_project_config(
        name="noop reuse",
        codename="noop-reuse",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )
    global_backend.project_config.save_intent(project_id, config)
    snap = global_backend.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)
    return build_real_orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster,
        scratch_dir=tmp_path / scratch,
        bbox=_BBOX,
        with_indicator=False,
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


@pytest.mark.integration
def test_identical_reapply_is_a_true_noop(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    global_backend, project_backend, _ = backends

    first = _orchestrator(backends, tmp_path, "scratch-1").run()
    assert first.status == "succeeded"
    before = _canonical_ids(project_backend)
    assert before["observations"], "fixture must produce observations"
    assert before["relationships"], "fixture must produce relationships"

    second = _orchestrator(backends, tmp_path, "scratch-2").run()
    assert second.status == "succeeded"
    after = _canonical_ids(project_backend)

    # THE gate: identical re-apply leaves every canonical id untouched.
    # Observation/relationship ids used to be reissued as fresh uuid4s on
    # every re-apply — id equality is only possible via the no-op path
    # (the rewrite path cannot preserve them).
    assert after == before


@pytest.mark.integration
def test_corrupt_manifest_falls_back_to_full_recompute(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """A manifest that fails validation must NEVER be trusted: the re-apply
    takes the full recompute path (observable as the old id churn) and still
    reaches the correct end state."""
    global_backend, project_backend, _ = backends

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

    # Full path ran: observations were retired + reinserted with fresh ids
    # (the pre-manifest behaviour), features stayed stable (deterministic
    # uuid5 + content no-op), and the row counts are unchanged.
    assert after["features"] == before["features"]
    assert after["observations"] != before["observations"]
    assert len(after["observations"]) == len(before["observations"])
    assert len(after["relationships"]) == len(before["relationships"])
