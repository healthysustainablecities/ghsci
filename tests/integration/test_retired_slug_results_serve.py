"""Tier 4 — a project holding results of a retired indicator still serves.

``dest_count_*`` left the registry (2026-12), but a project computed before that
keeps its result sets. The layers manifest, the indicator list and the city summary
must not trip on a slug the registry no longer knows.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.settings import CountryReference, CRSReference, RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
)
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.indicator_results import open_set, publish, seed_grid_result_set
from tests._support.workflow_plane import attach_workflow_plane, make_control_plane

RETIRED = "dest_count_bar"


@pytest.mark.integration
def test_project_with_retired_slug_results_still_serves(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        seed_project(
            app.state.control_plane.project_config,
            pid,
            make_project_config(
                name="Atlas",
                codename="atlas",
                region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
                metric_crs=CRSReference(id="EPSG:32631"),
                target_year=2024,
                country=CountryReference(code="ES"),
            ),
        )
        pb = backend.open_project_backend(pid)
        seed_grid_result_set(pb, [1.0, 2.0])
        pb.indicator_catalog.sync(
            CatalogManifest(
                definitions=[
                    IndicatorDefinitionRow(
                        slug=slug,
                        name=slug,
                        version="v1",
                        status="active",
                        computation_kind="direct",
                        implementation_ref="tests:fake",
                        result_grain="region",
                        value_type="numeric",
                        synced_at=datetime.now(UTC),
                    )
                    for slug in (RETIRED, "population_per_sqkm")
                ],
                inputs=[],
                dependencies=[],
                manifest_hash="retired_slug",
            )
        )
        retired = open_set(pb, RETIRED)
        pb.indicator_result.complete_result_set(
            retired.id, status="succeeded", completed_at=datetime.now(UTC)
        )
        publish(pb, pb.indicator_result.get_result_set(retired.id))

        client = TestClient(app)
        for path in ("layers", "indicators", "city-summary"):
            response = client.get(f"/api/v1/projects/{pid}/{path}")
            assert response.status_code == 200, (path, response.text)
