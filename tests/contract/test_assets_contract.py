"""The file inventory (``/assets``) on both editions says nothing of where the server
keeps a file."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.feature_seed import register_source, seed_raster_layer
from tests._support.workflow_plane import plane_with_project

pytestmark = pytest.mark.contract

URL = "https://download.geofabrik.de/europe/italy/centro-latest.osm.pbf"


def test_no_asset_says_where_its_file_is(backend_kind: str, tmp_path: Path) -> None:
    with open_backend(backend_kind, tmp_path) as opened:
        project = open_project(opened)
        pid, backend = project.project_id, project.backend
        source = register_source(backend, slot="osm", role="osm")

        def _register(uri: str, zone: Any, run: Any, **metadata: Any) -> None:
            backend.file_asset.register_file_asset(
                source_id=source if run else None,
                ingestion_run_id=run,
                zone=zone,
                storage_uri=uri,
                format="bin",
                metadata_json=metadata,
            )

        run = ingestion_run(backend)
        backend.ingestion_run.complete_ingestion_run(
            run, status="succeeded", completed_at=datetime.now(UTC)
        )
        # The operator's own file: the loader records the path it was copied from.
        _register(
            "/srv/raw/own.osm.pbf",
            "raw",
            run,
            fetched_from="/srv/staging/own.osm.pbf",
            fetch_mode="operator",
        )
        _register("/srv/raw/centro.osm.pbf", "raw", run, fetched_from=URL)
        _register("file:///srv/tiles/network.pmtiles", "serving", None, minzoom=0)
        # A step that wrote its layer and then failed: the reason names a path.
        facts = {"path": "/srv/cells.tif", "scenes_found": 3}
        seed_raster_layer(backend, slug="ndvi_year", facts=facts)
        [feature] = backend.feature.list_current_features(feature_type_slug="ndvi_year")
        backend.ingestion_run.complete_ingestion_run(
            feature.ingestion_run_id,
            status="failed",
            completed_at=datetime.now(UTC),
            error="No such file or directory: '/srv/cells.tif'",
        )

        client = TestClient(
            create_app(opened, control_plane=plane_with_project(tmp_path, pid))
        )
        response = client.get(f"/api/v1/projects/{pid}/assets")

    assert response.status_code == 200, response.text
    body = response.json()
    assert {i["file_name"]: i["metadata"] for i in body["items"]} == {
        "own.osm.pbf": {"fetch_mode": "operator"},
        "centro.osm.pbf": {"fetched_from": URL},  # a public address stays
        "network.pmtiles": {"minzoom": 0},
    }
    [read] = body["reads"]
    assert read["ingest"]["status"] == "failed"
    assert "/srv/" not in response.text
