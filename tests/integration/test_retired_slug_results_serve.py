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
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
)
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.grid import write_grid
from tests._support.indicator_results import (
    complete_on_grid,
    open_set,
    publish,
)
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    publish_data_preparation,
)

RETIRED = "dest_count_bar"


@pytest.mark.integration
def test_project_with_retired_slug_results_still_serves(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        config = make_project_config(
            name="Atlas",
            codename="atlas",
            region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
            metric_crs=CRSReference(id="EPSG:32631"),
            target_year=2024,
            country=CountryReference(code="ES"),
        )
        seed_project(app.state.control_plane.project_config, pid, config)
        snapshot = app.state.control_plane.project_config.create_snapshot(
            pid, config, source="api", code_version="t"
        )
        publish_data_preparation(
            app.state.control_plane, str(pid), config_snapshot_id=str(snapshot.id)
        )
        pb = backend.open_project_backend(pid)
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
                        result_grain="grid_cell",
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
        identity = {
            "config_snapshot_id": ConfigSnapshotId(snapshot.id),
            "network_mode": config.street_network.profile,
        }
        cells = list(write_grid(pb, {"a": (0, 0), "b": (0, 1)}).values())
        live = open_set(pb, "population_per_sqkm", **identity)
        live_done = complete_on_grid(
            pb, live.id, dict(zip(cells, [1.0, 2.0], strict=True))
        )
        retired = open_set(pb, RETIRED, **identity)
        retired_done = complete_on_grid(
            pb, retired.id, dict(zip(cells, [5.0, 6.0], strict=True))
        )
        publish(pb, retired_done, live_done)
        client = TestClient(app)
        for path in ("layers", "indicators", "city-summary"):
            response = client.get(f"/api/v1/projects/{pid}/{path}")
            assert response.status_code == 200, (path, response.text)
            if path == "indicators":
                slugs = {i["slug"] for i in response.json()["items"]}
                assert RETIRED not in slugs
                assert "population_per_sqkm" in slugs
                live = next(
                    i
                    for i in response.json()["items"]
                    if i["slug"] == "population_per_sqkm"
                )
                assert live["computed"] is True  # the project DB was read
            elif path == "city-summary":
                assert RETIRED not in {f["slug"] for f in response.json()["figures"]}
