"""A layer's download, on both editions: a satellite image is its stored pixels, and no
response says where the server keeps a file."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from ghsci.api import create_app
from ghsci.orchestration.rasters import composite_raster_key, rasters_dir
from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import ProjectId
from tests._support.backends import open_backend, open_project
from tests._support.feature_seed import seed_raster_layer
from tests._support.workflow_plane import plane_with_project

pytestmark = pytest.mark.contract

BANDS = ["lst", "lst_mask", "albedo", "albedo_mask"]
PIXELS = np.arange(24, dtype="float64").reshape(4, 2, 3) + 0.1
FACTS = {
    "path": "/srv/secret/cells.tif",
    "layer_key": "ab" * 32,
    "bands": BANDS,
    "method": "legacy_ee",
    "period": ["2025-06-01", "2025-09-01"],
}


@pytest.fixture
def city(backend_kind: str, tmp_path: Path) -> Iterator[tuple[TestClient, Any, Path]]:
    """The API over an empty project, its backend and its artifact folder."""
    with open_backend(backend_kind, tmp_path) as backend:
        project = open_project(backend)
        pid = project.project_id
        app = create_app(backend, control_plane=plane_with_project(tmp_path, pid))
        app.state.deployment = DeploymentConfig.model_validate(
            {"storage": {"data_dir": str(tmp_path)}}
        )
        client = TestClient(app, base_url=f"http://testserver/api/v1/projects/{pid}/")
        root = backend.project_lifecycle.artifacts_dir(ProjectId(pid))
        yield client, project.backend, root


def _store_image(root: Path) -> None:
    """The file the map draws, its bands unnamed as the loaders write them. It is kept
    under the band a layer draws: reflectivity, the third."""
    path = rasters_dir(root) / f"{composite_raster_key('ab' * 32, 3)}.tif"
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=3,
        height=2,
        count=4,
        dtype="float64",
        crs="EPSG:32632",
        transform=from_origin(400_000, 5_000_000, 1000, 1000),
    ) as out:
        out.write(PIXELS)


def test_a_satellite_image_downloads_as_its_pixels(
    city: tuple[TestClient, Any, Path],
) -> None:
    client, backend, root = city
    seed_raster_layer(backend, slug="landsat_hot_season", facts=FACTS)
    _store_image(root)

    response = client.get("layers/landsat_hot_season/export")

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/tiff"
    assert (
        'filename="landsat_hot_season.tif"' in response.headers["content-disposition"]
    )
    with MemoryFile(response.content) as memory, memory.open() as image:
        assert list(image.descriptions) == BANDS
        np.testing.assert_array_equal(image.read(), PIXELS)
        assert image.crs.to_epsg() == 32632
        assert image.transform == from_origin(400_000, 5_000_000, 1000, 1000)
        tags = image.tags()
    assert "Landsat" in tags["TITLE"]
    assert tags["ATTRIBUTION"] and tags["LICENCE"]
    assert (tags["PERIOD_START"], tags["PERIOD_END_EXCLUSIVE"]) == (
        "2025-06-01",
        "2025-09-01",
    )
    assert b"/srv/" not in response.content
    assert str(root).encode() not in response.content


@pytest.mark.parametrize(
    "facts", [None, FACTS, {"path": None, "layer_key": None, "reason": "no_scenes"}]
)
def test_no_image_is_an_error_and_not_an_outline(
    city: tuple[TestClient, Any, Path], facts: dict[str, Any] | None
) -> None:
    """Never read, its file gone, and no scene found."""
    client, backend, _ = city
    if facts is not None:
        seed_raster_layer(backend, slug="landsat_hot_season", facts=facts)

    response = client.get("layers/landsat_hot_season/export")

    assert response.status_code == 404
    assert "no satellite image" in response.json()["detail"]
    assert "/srv/" not in response.text


@pytest.mark.parametrize(
    ("slug", "route"),
    [
        ("network", "export"),
        ("network", "geojson"),
        ("landsat_hot_season", "geojson"),
    ],
)
def test_no_feature_says_where_its_file_is(
    city: tuple[TestClient, Any, Path], slug: str, route: str
) -> None:
    client, backend, _ = city
    facts = {
        "path": "/srv/cells.tif",
        "nodes_path": "/srv/nodes.parquet",
        "edges_path": "/srv/edges.parquet",
        "n_edges": 3,
    }
    seed_raster_layer(backend, slug=slug, facts=facts)

    response = client.get(f"layers/{slug}/{route}")

    assert response.status_code == 200, response.text
    [feature] = response.json()["features"]
    assert feature["properties"]["n_edges"] == 3
    assert "/srv/" not in response.text
