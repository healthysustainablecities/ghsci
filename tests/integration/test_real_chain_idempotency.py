"""Tier 4 — real-loader idempotency / feature-id stability (M6 slice 4).

Moved here from ``tests/e2e/test_resume_drill.py`` during the mandatory-OSM
conversion. These assert *genuine* loader data-path behaviour — ingestion-run
idempotency on changed bytes/params, feature-id stability across re-apply — so
they need the real ``[RegionLoader, RasterGridLoader]`` (+ ``population_per_sqkm``)
chain, NOT the full OSM chain a real ``/apply`` now resolves (OSM is mandatory,
its network fetch hangs). They drive the ``Orchestrator`` directly via the
validated ``tests/_support/real_chain.py`` helper rather than going through the
HTTP layer.

Per ``12_ORCHESTRATION.md`` "Idempotency at task dispatch (resume support)":
- Loaders re-run with deterministic idempotency_key, hitting the prior
  succeeded ingestion_run row when present.
- Changed params / changed source bytes / changed upstream output ⇒ a fresh
  ingestion_run (no silent reuse under stale lineage).
- Re-apply preserves feature ids so scenarios that reference baseline features
  by ``target_feature_id`` stay stable.
"""

from __future__ import annotations

import json
import subprocess
import sys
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


@pytest.fixture
def backends(tmp_path: Path) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        yield global_backend, project_backend, project_id


def _make_snapshot(
    plane: SqliteControlPlane,
    project_id: ProjectId,
    *,
    bbox: tuple[float, float, float, float],
    raster_path: Path,
) -> Any:
    """Persist a fresh config snapshot for one apply variation. The
    snapshot id distinguishes runs; the real loader params drive
    idempotency, so the config content here just needs to be valid."""
    cfg = make_project_config(
        region=RegionFromBounds(bbox=tuple(bbox)),
        population=make_population_source(
            params={"source_path": str(raster_path), "validate_as_cog": False}
        ),
    )
    seed_project(plane.project_config, project_id, cfg)
    return plane.project_config.create_snapshot(
        project_id, cfg, source="api", code_version="test"
    )


def _ingestion_ids(plane: SqliteControlPlane, run_id: Any) -> dict[str, Any]:
    """Map ``node_ref`` → ``ingestion_run_id`` for every loader task of the
    phase run ``run_id``."""
    return {
        t.node_ref: t.canonical_output_reference
        for t in plane.workflow.list_tasks(str(run_id))
        if t.task_kind == "loader_step" and t.canonical_output_reference is not None
    }


def _run_variation(
    global_backend: Any,
    project_backend: Any,
    project_id: ProjectId,
    seeded: dict[str, Any],
    *,
    plane: SqliteControlPlane,
    raster_path: Path,
    bbox: tuple[float, float, float, float],
    scratch_dir: Path,
) -> Any:
    """Build + run one apply variation of the real chain; return the
    final run row."""
    snap = _make_snapshot(plane, project_id, bbox=bbox, raster_path=raster_path)
    orch = build_real_orchestrator(
        global_backend=plane_progress(plane, project_id),
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster_path,
        scratch_dir=scratch_dir,
        bbox=bbox,
    )
    return orch.run()


@pytest.mark.integration
def test_changed_loader_params_create_distinct_ingestion_runs(
    backends: tuple[Any, Any, ProjectId], plane: SqliteControlPlane, tmp_path: Path
) -> None:
    """Regression (Codex M6 adversarial review): the deterministic
    idempotency key must include validated loader params / source bytes
    so a second apply with a byte-distinct raster (or a different bbox)
    creates fresh ingestion_run rows instead of silently reusing the
    prior succeeded ones (which would leave lineage rows claiming the
    new run used old logical inputs)."""
    global_backend, project_backend, project_id = backends
    seeded = seed_real_chain_backend(project_backend)

    # Both rasters cover 0.4 deg: the 3rd apply widens the region to that, and a region
    # past the raster is refused (the grid would be a short count). Same bytes, so the
    # only thing that changes there is the upstream region.
    big = {"shape": (4, 4), "origin": (0.0, 0.4), "pixel": 0.1}
    raster_a = write_population_raster(tmp_path / "pop_a.tif", base=100.0, **big)
    raster_b = write_population_raster(tmp_path / "pop_b.tif", base=9999.0, **big)
    bbox = (0.0, 0.0, 0.2, 0.2)

    a = _run_variation(
        global_backend,
        project_backend,
        project_id,
        seeded,
        plane=plane,
        raster_path=raster_a,
        bbox=bbox,
        scratch_dir=tmp_path / "scratch_a",
    )
    assert a.status == "succeeded"
    a_ids = _ingestion_ids(plane, a.id)

    # 2nd apply: byte-distinct raster at a different path → raster_grid
    # loader's idempotency key (params + source bytes) must differ → a
    # fresh ingestion_run. region params are unchanged.
    b = _run_variation(
        global_backend,
        project_backend,
        project_id,
        seeded,
        plane=plane,
        raster_path=raster_b,
        bbox=bbox,
        scratch_dir=tmp_path / "scratch_b",
    )
    assert b.status == "succeeded"
    b_ids = _ingestion_ids(plane, b.id)

    pop_a = next(v for k, v in a_ids.items() if "raster_grid" in k)
    pop_b = next(v for k, v in b_ids.items() if "raster_grid" in k)
    assert pop_a != pop_b, (
        "raster_grid loader reused prior ingestion_run despite changed raster"
    )

    # region params unchanged across a and b → same ingestion_run reused.
    region_a = next(v for k, v in a_ids.items() if "region" in k)
    region_b = next(v for k, v in b_ids.items() if "region" in k)
    assert region_a == region_b, (
        "region loader created a fresh ingestion_run despite unchanged params"
    )

    # 3rd apply: change bbox → region loader's params change → fresh
    # ingestion_run for region. Upstream change must propagate, so
    # raster_grid's key (which folds the upstream ingestion_run_id) also
    # changes.
    c = _run_variation(
        global_backend,
        project_backend,
        project_id,
        seeded,
        plane=plane,
        raster_path=raster_a,
        bbox=(0.0, 0.0, 0.4, 0.4),
        scratch_dir=tmp_path / "scratch_c",
    )
    assert c.status == "succeeded"
    c_ids = _ingestion_ids(plane, c.id)

    region_c = next(v for k, v in c_ids.items() if "region" in k)
    assert region_a != region_c, (
        "region loader reused prior ingestion_run despite bbox change"
    )
    pop_c = next(v for k, v in c_ids.items() if "raster_grid" in k)
    assert pop_a != pop_c, (
        "raster_grid loader reused prior ingestion_run despite a change "
        "upstream (region produced different output)"
    )


@pytest.mark.integration
def test_changed_bytes_at_same_path_create_distinct_ingestion_runs(
    backends: tuple[Any, Any, ProjectId], plane: SqliteControlPlane, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #3): if the file at ``source_path``
    is REWRITTEN between applies (same path, different bytes), the
    RasterGridLoader's ``source_fingerprint`` must extend the
    idempotency key with the SHA-256 of the file's current contents.
    Without that, the second apply collides on the prior key, reuses
    the succeeded ingestion_run, and writes canonical rows under stale
    lineage."""
    global_backend, project_backend, project_id = backends
    seeded = seed_real_chain_backend(project_backend)

    raster = tmp_path / "pop.tif"
    write_population_raster(raster, base=100.0)
    bbox = (0.0, 0.0, 0.2, 0.2)

    a = _run_variation(
        global_backend,
        project_backend,
        project_id,
        seeded,
        plane=plane,
        raster_path=raster,
        bbox=bbox,
        scratch_dir=tmp_path / "scratch_a",
    )
    assert a.status == "succeeded"
    a_ids = _ingestion_ids(plane, a.id)

    # Rewrite the SAME path with byte-distinct contents.
    write_population_raster(raster, base=9999.0)
    b = _run_variation(
        global_backend,
        project_backend,
        project_id,
        seeded,
        plane=plane,
        raster_path=raster,
        bbox=bbox,
        scratch_dir=tmp_path / "scratch_b",
    )
    assert b.status == "succeeded"
    b_ids = _ingestion_ids(plane, b.id)

    pop_a = next(v for k, v in a_ids.items() if "raster_grid" in k)
    pop_b = next(v for k, v in b_ids.items() if "raster_grid" in k)
    assert pop_a != pop_b, (
        "RasterGridLoader reused prior ingestion_run despite changed raster "
        "bytes at the same source_path — source_fingerprint not in the "
        "idempotency key"
    )


@pytest.mark.integration
def test_re_apply_preserves_feature_ids_for_scenario_stability(
    backends: tuple[Any, Any, ProjectId], plane: SqliteControlPlane, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #28): re-applying the same config
    used to generate fresh ``feature_id`` values for every cell,
    breaking scenarios that reference baseline features by
    ``target_feature_id``. The fix: loaders that pre-allocate ids use
    ``uuid5`` over the identity tuple so the SAME logical row keeps the
    SAME id across applies, and ``bulk_insert_features`` no-ops when an
    existing current row already matches."""
    global_backend, project_backend, project_id = backends
    seeded = seed_real_chain_backend(project_backend)

    raster = write_population_raster(tmp_path / "pop.tif", base=1.0)
    bbox = (0.0, 0.0, 0.2, 0.2)

    a = _run_variation(
        global_backend,
        project_backend,
        project_id,
        seeded,
        plane=plane,
        raster_path=raster,
        bbox=bbox,
        scratch_dir=tmp_path / "scratch_a",
    )
    assert a.status == "succeeded"
    cells_a = project_backend.feature.list_current_features(
        feature_type_slug="grid_cell"
    )
    ids_a = {c.id for c in cells_a}
    assert len(ids_a) == 4

    b = _run_variation(
        global_backend,
        project_backend,
        project_id,
        seeded,
        plane=plane,
        raster_path=raster,
        bbox=bbox,
        scratch_dir=tmp_path / "scratch_b",
    )
    assert b.status == "succeeded"
    ids_b = {
        c.id
        for c in project_backend.feature.list_current_features(
            feature_type_slug="grid_cell"
        )
    }

    assert ids_b == ids_a, (
        "re-apply changed grid_cell feature ids — scenarios pointing at "
        f"baseline features would break.\nbefore={ids_a}\nafter={ids_b}"
    )


@pytest.mark.integration
def test_re_apply_reaches_same_end_state_and_reuses_ingestion_runs(
    backends: tuple[Any, Any, ProjectId], plane: SqliteControlPlane, tmp_path: Path
) -> None:
    """Drill (was ``test_re_apply_after_cancellation_reaches_same_end_state``):
    re-applying the same config reaches the same terminal succeeded end
    state — same region + grid cells — and the loaders' deterministic
    idempotency keys reuse the prior succeeded ingestion_run rows.

    SIMPLIFICATION (mandatory-OSM conversion): the original drove a
    mid-run cancellation through the HTTP layer + event bus before
    re-applying. Faithfully reproducing cancellation through the direct
    Orchestrator is brittle, so this preserves the *end-state* intent —
    re-run identical inputs, assert same end state (1 region + 4 cells,
    succeeded) and reused ingestion runs — without simulating the cancel
    step. The orphaned-run reconciliation path is covered separately by
    ``tests/e2e/test_resume_drill.py``."""
    global_backend, project_backend, project_id = backends
    seeded = seed_real_chain_backend(project_backend)

    raster = write_population_raster(tmp_path / "pop.tif", base=1.0)
    bbox = (0.0, 0.0, 0.2, 0.2)

    first = _run_variation(
        global_backend,
        project_backend,
        project_id,
        seeded,
        plane=plane,
        raster_path=raster,
        bbox=bbox,
        scratch_dir=tmp_path / "scratch1",
    )
    assert first.status == "succeeded"
    assert (
        len(project_backend.feature.list_current_features(feature_type_slug="region"))
        == 1
    )
    cells_first = project_backend.feature.list_current_features(
        feature_type_slug="grid_cell"
    )
    assert len(cells_first) == 4
    first_ids = _ingestion_ids(plane, first.id)

    # Re-apply identical inputs → same terminal state, deterministic
    # idempotency keys collide with the prior succeeded rows → reuse.
    second = _run_variation(
        global_backend,
        project_backend,
        project_id,
        seeded,
        plane=plane,
        raster_path=raster,
        bbox=bbox,
        scratch_dir=tmp_path / "scratch2",
    )
    assert second.status == "succeeded"
    assert (
        len(project_backend.feature.list_current_features(feature_type_slug="region"))
        == 1
    )
    assert (
        len(
            project_backend.feature.list_current_features(feature_type_slug="grid_cell")
        )
        == 4
    )
    second_ids = _ingestion_ids(plane, second.id)

    # Loader ingestion_run rows are reused across the two identical
    # applies (deterministic-key reuse).
    for node_ref, ing_a in first_ids.items():
        assert second_ids.get(node_ref) == ing_a, (
            f"loader {node_ref} did not reuse the prior ingestion_run "
            f"({ing_a} vs {second_ids.get(node_ref)})"
        )


@pytest.mark.integration
def test_duckdb_real_chain_reapply_subprocess_exits_cleanly(
    tmp_path: Path,
) -> None:
    """Regression for DuckDB 1.5.x fatal primary-key ART aborts on
    re-apply. The full Las Palmas chain is too network-bound for CI,
    so this runs the synthetic real_chain in a separate Python process
    and captures stdout/stderr in the same worker-log style used by
    ``spawn_worker``. A native DuckDB fatal would surface as SIGABRT
    (return code -6) and no terminal success JSON."""

    log_path = tmp_path / "scratch" / "worker-synthetic-reapply.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    child = f"""
import json
from pathlib import Path
from uuid import uuid4

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support.real_chain import run_real_apply, write_population_raster

root = Path({str(tmp_path)!r})
deployment = DeploymentConfig.model_validate({{
    "storage": {{
        "data_dir": str(root / "data"),
        "global_db_path": str(root / "data" / "global.duckdb"),
        "project_db_dir": str(root / "data" / "projects"),
    }}
}})
backend = DuckdbBackend(deployment)
plane = SqliteControlPlane(root / "control.sqlite")
project_id = ProjectId(uuid4())
raster = write_population_raster(
    root / "pop.tif",
    base=1.0,
    shape=(30, 30),
    origin=(0.0, 3.0),
    pixel=0.1,
)
bbox = (0.0, 0.0, 3.0, 3.0)
try:
    _snap1, first, _seeded1 = run_real_apply(
        global_backend=backend,
        plane=plane,
        project_id=project_id,
        tmp_path=root,
        bbox=bbox,
        raster_path=raster,
        scratch_name="scratch_a",
    )
    _snap2, second, _seeded2 = run_real_apply(
        global_backend=backend,
        plane=plane,
        project_id=project_id,
        tmp_path=root,
        bbox=bbox,
        raster_path=raster,
        scratch_name="scratch_b",
    )
    _snap3, third, _seeded3 = run_real_apply(
        global_backend=backend,
        plane=plane,
        project_id=project_id,
        tmp_path=root,
        bbox=bbox,
        raster_path=raster,
        scratch_name="scratch_c",
    )
    project_backend = backend.open_project_backend(project_id)
    print(json.dumps({{
        "statuses": [first.status, second.status, third.status],
        "run_ids": [str(first.id), str(second.id), str(third.id)],
        "grid_cells": len(project_backend.feature.list_current_features(
            feature_type_slug="grid_cell"
        )),
    }}))
finally:
    plane.close()
    backend.close()
"""

    with log_path.open("wb") as log_file:
        proc = subprocess.run(
            [sys.executable, "-c", child],
            stdout=log_file,
            stderr=subprocess.STDOUT,
            timeout=120,
            check=False,
        )

    log_text = log_path.read_text()
    assert proc.returncode == 0, log_text  # 0 ⇒ no SIGABRT (-6) and no error exit
    assert "duckdb::FatalException" not in log_text
    assert "data-preparation worker exited (code=-6)" not in log_text

    payload = json.loads(log_text.strip().splitlines()[-1])
    assert payload["statuses"] == ["succeeded", "succeeded", "succeeded"]
    assert payload["grid_cells"] == 900
