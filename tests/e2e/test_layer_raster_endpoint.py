"""Tier 5 — ``GET /api/v1/projects/{id}/layers/{slug}/raster``: one band of a
satellite layer, for the map to colour."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from ghsci.api import create_app
from ghsci.storage.ids import IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import attach_workflow_plane, make_control_plane

pytestmark = pytest.mark.e2e

# POLYGON((0 0, 1 0, 1 1, 0 0))
_TRIANGLE = (
    "0103000000010000000400000000000000000000000000000000000000"
    "000000000000F03F0000000000000000000000000000F03F000000000000F03F"
    "00000000000000000000000000000000"
)
KEY = "c0ffee" * 10 + "abcd"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            attach_workflow_plane(
                create_app(backend, control_plane=make_control_plane(tmp_path))
            )
        )


def _file(tmp_path: Path) -> Path:
    """Two bands, as the Sentinel-2 hot-season file has before its counts."""
    path = tmp_path / "sentinel2.tif"
    ndvi = np.full((20, 30), 0.5, dtype="float32")
    ndbi = np.full((20, 30), -0.125, dtype="float32")
    ndbi[:, :10] = np.nan
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=30,
        height=20,
        count=2,
        dtype="float32",
        crs="EPSG:32633",
        transform=from_origin(500_000.0, 5_500_000.0, 40.0, 40.0),
        nodata=np.nan,
    ) as dst:
        dst.write(np.stack([ndvi, ndbi]))
    return path


def _project(client: TestClient, slug: str, facts: dict[str, Any]) -> str:
    pid = str(uuid4())
    backend = client.app.state.backend  # type: ignore[attr-defined]
    client.app.state.control_plane.project_config.save_draft(  # type: ignore[attr-defined]
        ProjectId(UUID(pid)),
        name="Mini",
        codename="mini",
        config={"name": "Mini", "codename": "mini"},
        create_if_absent=True,
    )
    pb = backend.open_project_backend(ProjectId(UUID(pid)))
    source = pb.source_catalog.register_or_get_source(
        slot_name=slug,
        provider="derived",
        storage_type="raster",
        integration_role="custom",
        loader=slug,
        upstream_version="v1",
        preset_id=None,
        citation={"title": "t", "attribution": "a", "license": "l", "citations": []},
    )
    feature_type = pb.feature_type.upsert_feature_type(
        type_slug=slug, name=slug, geometry_family="polygon"
    )
    pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=feature_type.id,
                type_slug=slug,
                source_id=source.id,
                ingestion_run_id=IngestionRunId(uuid4()),
                geometry_wkb_hex=_TRIANGLE,
                source_record_ref=slug,
                attributes_json=facts,
                valid_from=datetime(2026, 12, 7, tzinfo=UTC),
            )
        ]
    )
    return pid


def test_a_raster_layer_serves_the_band_the_registry_names(
    client: TestClient, tmp_path: Path
) -> None:
    pid = _project(
        client,
        "s2_hot_season",
        {
            "path": str(_file(tmp_path)),
            "layer_key": KEY,
            "bands": ["ndvi", "ndbi", "ndvi_count", "ndbi_count"],
        },
    )
    url = f"/api/v1/projects/{pid}/layers/s2_hot_season/raster"
    response = client.get(url, params={"v": KEY[:16]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["unit"], body["scale"], body["nodata"]) == ("index", 10_000, -32768)
    values = np.frombuffer(base64.b64decode(body["values"]), dtype="<i2")
    assert values.size == body["width"] * body["height"]
    # built-up, not the file's first band; and its gap is kept
    assert set(np.unique(values)) == {-32768, -1250}
    west, south, east, north = body["bounds"]
    assert 14.9 < west < east < 15.1 and 49.6 < south < north < 49.7
    # the file the manifest named: kept for good
    assert "immutable" in response.headers["cache-control"]
    assert response.headers["etag"]
    # another file's key: answered, and asked again next time
    stale = client.get(url, params={"v": "0" * 16})
    assert stale.status_code == 200
    assert "immutable" not in stale.headers["cache-control"]
    assert (
        client.get(url, headers={"if-none-match": response.headers["etag"]}).status_code
        == 304
    )


def test_what_cannot_be_drawn_is_not_found(client: TestClient, tmp_path: Path) -> None:
    # found no scene
    pid = _project(
        client, "landsat_hot_season", {"path": None, "layer_key": None, "bands": []}
    )
    assert (
        client.get(f"/api/v1/projects/{pid}/layers/landsat_hot_season/raster")
    ).status_code == 404
    # never built
    assert (
        client.get(f"/api/v1/projects/{pid}/layers/ndvi_year/raster")
    ).status_code == 404
    # not a raster, and not a layer
    for slug in ("grid_cell", "nope"):
        response = client.get(f"/api/v1/projects/{pid}/layers/{slug}/raster")
        assert response.status_code == 404
    # a file since removed from disk
    gone = _project(
        client,
        "ndvi_year",
        {"path": str(tmp_path / "gone.tif"), "layer_key": KEY, "bands": ["ndvi"]},
    )
    assert (
        client.get(f"/api/v1/projects/{gone}/layers/ndvi_year/raster")
    ).status_code == 404
