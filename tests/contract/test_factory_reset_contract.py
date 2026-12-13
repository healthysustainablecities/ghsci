"""Tier 3 — the factory reset, through the route, over the state a used
deployment actually holds.

The deployment's reset failed on 2026-09-09 with an IntegrityError from the
control-plane purge after PostgreSQL had already been emptied. No gate caught
it: the route tests lived in tier 4 (not run by the release gate) and none of
them attached a control plane, so the plane purge never ran through the route
at all — and the fixtures held no completed workflow, so even the purge's own
test never met a ``project_phase_state`` row. Both gaps are closed here, in
the tier the release gate runs.
"""

from __future__ import annotations

import struct
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

import numpy as np
import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
    ColumnarObservations,
)
from ghsci.storage.interfaces.project_config import UnknownProjectError
from tests._support.backends import open_backend, open_project
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    seed_completed_workflow,
)

pytestmark = pytest.mark.contract

_PLANE_TABLES = (
    "projects",
    "project_config_snapshot",
    "workflow_runs",
    "phase_runs",
    "task_runs",
    "phase_outputs",
    "project_phase_state",
)


def _plane_counts(plane: Any) -> dict[str, int]:
    con = plane._con  # noqa: SLF001 - contract probe
    return {
        t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in _PLANE_TABLES
    }


def test_factory_reset_route_purges_completed_workflows(tmp_path: Path) -> None:
    """``POST /system/reset`` with an attached control plane holding two
    projects' completed workflows — one reusing an output, one marked stale —
    answers 204 and leaves both stores empty."""
    with open_backend("duckdb", tmp_path) as backend:
        app = create_app(backend, control_plane=make_control_plane(tmp_path))
        attach_workflow_plane(app)
        plane = app.state.control_plane
        projects = []
        for codename, shape in (("turin", {"reuse": True}), ("parma", {"stale": True})):
            project_id = str(open_project(backend).project_id)
            plane.project_config.save_draft(
                project_id,
                name=codename,
                codename=codename,
                config={},
                create_if_absent=True,
            )
            seed_completed_workflow(plane, project_id, **shape)
            projects.append(project_id)
        assert _plane_counts(plane)["project_phase_state"] == 2

        response = TestClient(app).post(
            "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
        )

        assert response.status_code == 204, response.text
        assert _plane_counts(plane) == dict.fromkeys(_PLANE_TABLES, 0)
        for project_id in projects:
            with pytest.raises(UnknownProjectError):
                plane.project_config.get_project(project_id)  # type: ignore[arg-type]


def _batch(handle: Any, n: int) -> ColumnarCuratedBatch:
    ftype = handle.feature_type.upsert_feature_type(
        type_slug="cell", name="Cell", geometry_family="point"
    )
    source = handle.source_catalog.register_or_get_source(
        slot_name="population",
        provider="contract",
        storage_type="raster",
        integration_role="population",
        loader="contract",
        upstream_version="v1",
        citation={"title": "t", "attribution": "a", "license": "l"},
    )
    now = datetime.now(UTC)
    salt = uuid4()
    return ColumnarCuratedBatch(
        features=ColumnarFeatures(
            ids=[uuid5(NAMESPACE_URL, f"reset/{salt}/{i}") for i in range(n)],
            geometry_wkb=[struct.pack("<BIdd", 1, 1, i * 0.001, 0.0) for i in range(n)],
            source_record_ref=[f"r-{i}" for i in range(n)],
            attributes_json=[{} for _ in range(n)],
            feature_type_id=ftype.id,
            type_slug="cell",
            source_id=source.id,
            ingestion_run_id=handle.contract_ingestion_run_id,
            valid_from=now,
        ),
        observations=ColumnarObservations(
            feature_idx=np.arange(n, dtype=np.int64),
            value_numeric=[1.0] * n,
            quality_flag=["ok"] * n,
            lineage_json=[{"band": 1}] * n,
            attribute_key="population_total",
            unit="people",
            source_id=source.id,
            ingestion_run_id=handle.contract_ingestion_run_id,
            valid_from=now,
        ),
        materialize_applied_rows=False,
    )


def test_purge_global_state_clears_every_project(
    backend_kind: str, tmp_path: Path
) -> None:
    """The backend half of the reset, on every edition the release gate runs:
    projects with curated rows and a materialized layers manifest in place,
    purged, no manifest left — and on Postgres no project anchor or partition
    survives. (The projects themselves are the control plane's, purged by its
    own reset.)"""
    with open_backend(backend_kind, tmp_path) as backend:
        project_ids = []
        for _ in range(2):
            project = open_project(backend)
            project.backend.apply_curated_write_batch(_batch(project.backend, 20))
            backend.project_layers_manifest.put(
                project_id=project.project_id, version="v1", manifest_json={"k": 1}
            )
            project_ids.append(project.project_id)

        backend.purge_global_state()

        for project_id in project_ids:
            assert backend.project_layers_manifest.get(project_id) is None

        if backend_kind == "postgres":
            with backend._connections.connection() as conn:  # noqa: SLF001 - contract probe
                (anchors,) = conn.execute("SELECT count(*) FROM projects").fetchone()
                (features,) = conn.execute("SELECT count(*) FROM feature").fetchone()
                (partitions,) = conn.execute(
                    "SELECT count(*) FROM pg_inherits i "
                    "JOIN pg_class c ON c.oid = i.inhrelid "
                    "WHERE pg_get_expr(c.relpartbound, c.oid) <> 'DEFAULT' "
                    "AND i.inhparent IN ('feature'::regclass, 'observation'::regclass, "
                    "'observation_lineage'::regclass, 'feature_relationship'::regclass, "
                    "'indicator_result'::regclass)"
                ).fetchone()
            assert anchors == 0
            assert features == 0
            assert partitions == 0
