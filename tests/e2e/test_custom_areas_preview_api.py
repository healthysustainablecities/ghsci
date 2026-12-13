"""Tier 5 — the custom-areas preview API."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import box

import ghsci.api.routes.custom_areas as custom_areas_routes
from ghsci.api import create_app
from ghsci.settings import DeploymentConfig
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane

URL = "/api/v1/custom-areas/preview"
REGION = {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0], "buffer_m": 0}


@pytest.fixture
def app(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as backend:
        yield create_app(backend, control_plane=make_control_plane(tmp_path))


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    gpd.GeoDataFrame(
        {"barrio": ["Vegueta", "Triana"]},
        geometry=[box(0, 0, 0.5, 1), box(0.5, 0, 1.5, 1)],
        crs="EPSG:4326",
    ).to_file(path, driver="GPKG")
    return path


@pytest.mark.e2e
def test_preview_returns_the_areas_over_the_region(app: Any, tmp_path: Path) -> None:
    path = _write(tmp_path / "areas.gpkg")
    response = TestClient(app).post(
        URL,
        json={"region": REGION, "areas": {"path": str(path), "name_column": "barrio"}},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert [f["properties"]["name"] for f in body["areas"]["features"]] == [
        "Vegueta",
        "Triana",
    ]
    assert [f["properties"]["row"] for f in body["outside"]["features"]] == [1]
    assert body["columns"] == ["barrio"]
    assert body["skipped"] == []
    assert body["skipped_counts"] == {}
    assert body["file_overlaps"] is False
    assert body["region"]["type"] == "Polygon"
    assert body["bbox"] == pytest.approx([0.0, 0.0, 1.5, 1.0])


@pytest.mark.e2e
def test_preview_bad_file_is_400(app: Any, tmp_path: Path) -> None:
    path = _write(tmp_path / "areas.gpkg")
    client = TestClient(app)

    unknown_column = client.post(
        URL,
        json={"region": REGION, "areas": {"path": str(path), "name_column": "nope"}},
    )
    missing = client.post(
        URL,
        json={"region": REGION, "areas": {"path": str(tmp_path / "missing.gpkg")}},
    )
    junk = tmp_path / "junk.geojson"
    junk.write_text("not a file of areas")
    unreadable = client.post(URL, json={"region": REGION, "areas": {"path": str(junk)}})

    assert unknown_column.status_code == 400
    assert unknown_column.json()["code"] == "region_resolution_failed"
    assert "no column 'nope'" in unknown_column.json()["detail"]
    assert missing.status_code == 400
    assert missing.json()["code"] == "region_resolution_failed"
    assert unreadable.status_code == 400
    assert unreadable.json()["code"] == "region_resolution_failed"


@pytest.mark.e2e
def test_preview_where_comparing_unlike_types_is_400(app: Any, tmp_path: Path) -> None:
    path = tmp_path / "areas.gpkg"
    gpd.GeoDataFrame(
        {"pop": [10]}, geometry=[box(0, 0, 1, 1)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG")

    response = TestClient(app).post(
        URL, json={"region": REGION, "areas": {"path": str(path), "where": "pop > 'x'"}}
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "region_resolution_failed"
    assert "compares a column" in response.json()["detail"]


@pytest.mark.e2e
def test_preview_where_on_an_unknown_column_is_400(app: Any, tmp_path: Path) -> None:
    path = _write(tmp_path / "areas.gpkg")

    response = TestClient(app).post(
        URL,
        json={"region": REGION, "areas": {"path": str(path), "where": "missing == 1"}},
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "region_resolution_failed"
    assert (
        "column the file does not have. It has: barrio." in (response.json()["detail"])
    )


@pytest.mark.e2e
def test_preview_other_users_file_is_400(
    app: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uploads = tmp_path / "uploads"
    theirs = _write(uploads / "u" / "bob" / "areas.gpkg")
    app.state.deployment = DeploymentConfig.model_validate(
        {"storage": {"uploads_dir": str(uploads)}}
    )
    monkeypatch.setattr(custom_areas_routes, "request_owner_id", lambda _r: "alice")

    response = TestClient(app).post(
        URL, json={"region": REGION, "areas": {"path": str(theirs)}}
    )

    assert response.status_code == 400
    assert response.json()["code"] == "region_resolution_failed"


@pytest.mark.e2e
def test_preview_malformed_body_is_400(app: Any) -> None:
    """The app answers every request-validation failure with a 400 problem
    (``request_validation_handler``), not FastAPI's default 422."""
    client = TestClient(app)
    for body in (
        {"region": REGION},
        {"region": REGION, "areas": {"path": "a.gpkg", "colour": "red"}},
        {"region": {"kind": "circle"}, "areas": {"path": "a.gpkg"}},
    ):
        response = client.post(URL, json=body)
        assert response.status_code == 400, body
        assert response.json()["code"] == "request_validation_failed"


@pytest.mark.e2e
def test_preview_where_that_is_not_a_condition_is_400(app: Any, tmp_path: Path) -> None:
    path = tmp_path / "areas.gpkg"
    gpd.GeoDataFrame(
        {"pop": [10]}, geometry=[box(0, 0, 1, 1)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG")

    response = TestClient(app).post(
        URL, json={"region": REGION, "areas": {"path": str(path), "where": "pop"}}
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "region_resolution_failed"
    assert "not a true/false condition" in response.json()["detail"]


@pytest.mark.e2e
@pytest.mark.parametrize(
    "where", ["kind is None", "kind is not None", "flag and 3", "code | 1"]
)
def test_preview_where_pandas_cannot_evaluate_is_400(
    app: Any, tmp_path: Path, where: str
) -> None:
    path = tmp_path / "areas.gpkg"
    gpd.GeoDataFrame(
        {"kind": ["a"], "flag": [1], "code": [3]},
        geometry=[box(0, 0, 1, 1)],
        crs="EPSG:4326",
    ).to_file(path, driver="GPKG")

    response = TestClient(app).post(
        URL, json={"region": REGION, "areas": {"path": str(path), "where": where}}
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "region_resolution_failed"
    assert "The where filter" in response.json()["detail"]


@pytest.mark.e2e
def test_preview_of_a_file_with_no_geometry_is_400(app: Any, tmp_path: Path) -> None:
    import pandas as pd
    import pyogrio

    path = tmp_path / "areas.gpkg"
    pyogrio.write_dataframe(pd.DataFrame({"a": [1]}), path, driver="GPKG")

    response = TestClient(app).post(
        URL, json={"region": REGION, "areas": {"path": str(path)}}
    )

    assert response.status_code == 400, response.text
    assert "no shapes" in response.json()["detail"]
