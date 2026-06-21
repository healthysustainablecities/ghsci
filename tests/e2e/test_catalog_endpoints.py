"""Tier 5 — ``/api/v1/catalog/*`` endpoints + ETag round-trip."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from tests._support.duckdb_backend import duckdb_backend


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(create_app(backend))


@pytest.mark.e2e
def test_enums_endpoint_returns_static_vocabularies(client: TestClient) -> None:
    response = client.get("/api/v1/catalog/enums")
    assert response.status_code == 200
    body = response.json()
    assert "spatial_containment" in body["relationship_kinds"]
    assert "annual" in body["update_frequencies"]
    assert any(c["code"] == "AU" for c in body["countries"])
    assert any(c["code"] == "IT" and c["name"] == "Italy" for c in body["countries"])
    assert len(body["countries"]) > 150
    assert any(crs["id"] == "EPSG:4326" for crs in body["crs"])
    assert response.headers["cache-control"] == ("public, max-age=300, must-revalidate")
    assert response.headers["etag"].startswith('"')


@pytest.mark.e2e
def test_etag_round_trip_returns_304(client: TestClient) -> None:
    initial = client.get("/api/v1/catalog/enums")
    etag = initial.headers["etag"]
    follow_up = client.get("/api/v1/catalog/enums", headers={"If-None-Match": etag})
    assert follow_up.status_code == 304
    assert follow_up.headers["etag"] == etag


@pytest.mark.e2e
def test_presets_endpoint_lists_bundled_entries(client: TestClient) -> None:
    response = client.get("/api/v1/catalog/presets")
    assert response.status_code == 200
    ids = {item["id"] for item in response.json()["items"]}
    assert {"ghs_pop_2023a", "osm_geofabrik_planet_latest"} <= ids


@pytest.mark.e2e
def test_presets_endpoint_filterable_by_loader(client: TestClient) -> None:
    response = client.get(
        "/api/v1/catalog/presets", params={"loader": "raster_grid_loader"}
    )
    assert response.status_code == 200
    ids = {item["id"] for item in response.json()["items"]}
    # All three population presets ride RasterGridLoader (upload + the two
    # auto-fetch providers); the filter must return exactly these.
    assert ids == {"ghs_pop_2023a", "worldpop_r2025a", "ghsl_ghs_pop_r2023a"}


@pytest.mark.e2e
def test_loaders_endpoint_lists_registered_loaders(client: TestClient) -> None:
    response = client.get("/api/v1/catalog/loaders")
    assert response.status_code == 200
    slugs = {item["slug"] for item in response.json()["items"]}
    assert {"raster_grid_loader", "osm_loader", "gtfs_loader"} <= slugs


@pytest.mark.e2e
def test_metrics_endpoint_lists_metric_families(client: TestClient) -> None:
    response = client.get("/api/v1/catalog/metrics")
    assert response.status_code == 200
    families = {item["key"]: item for item in response.json()["items"]}

    # An access metric spans three grains and defaults to the choropleth grain.
    access = families["sp_access_fresh_food_market_score"]
    assert access["default_grain"] == "grid_cell"
    assert [(g["grain"], g["slug"]) for g in access["grains"]] == [
        ("sample_point", "sp_access_fresh_food_market_score"),
        ("grid_cell", "pct_access_500m_fresh_food_market_score"),
        ("region", "pop_pct_access_500m_fresh_food_market_score"),
    ]
    # Population density groups two direct grains via its explicit tag.
    assert [g["grain"] for g in families["population_density"]["grains"]] == [
        "grid_cell",
        "region",
    ]
    assert response.headers["cache-control"] == "public, max-age=300, must-revalidate"
    assert response.headers["etag"].startswith('"')
