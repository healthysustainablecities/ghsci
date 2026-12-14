"""Tier 5 — region preview, place resolve, and current-region API."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import geopandas as gpd
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import box

from ghsci.api import create_app
from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.settings import (
    CountryReference,
    CRSReference,
    DeploymentConfig,
    ProjectConfig,
    RegionFromBounds,
    RegionFromPlace,
)
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.testing import (
    FakeGeocodingService,
    make_geocode_result,
    make_project_config,
)
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane


@pytest.fixture
def app_and_backend(tmp_path: Path) -> Iterator[tuple[Any, Any]]:
    with duckdb_backend(tmp_path) as backend:
        yield create_app(backend, control_plane=make_control_plane(tmp_path)), backend


@pytest.fixture
def client(app_and_backend: tuple[Any, Any]) -> TestClient:
    app, _backend = app_and_backend
    return TestClient(app)


def _polygon_geojson() -> dict[str, Any]:
    return {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]],
    }


def _write_vector(path: Path, geom: Any, *, crs: str | None) -> None:
    gpd.GeoDataFrame([{"name": "alpha"}], geometry=[geom], crs=crs).to_file(
        path, driver="GPKG"
    )


def _preview_file(client: TestClient, path: Path) -> dict[str, Any]:
    response = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": str(path)}},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _project_config() -> ProjectConfig:
    # Complete, apply-valid config via the shared factory (mandatory
    # Mode-B OSM + metadata included); name/codename/region/CRS
    # overrides preserve this module's "atlas" assertions.
    return make_project_config(
        name="Atlas",
        codename="atlas",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        metric_crs=CRSReference(id="EPSG:32631"),
        target_year=2024,
        country=CountryReference(code="ES"),
    )


def _seed_current_region(backend: Any, project_id: ProjectId) -> None:
    project_backend = backend.open_project_backend(project_id)
    ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    source = project_backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        integration_role="region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Region",
            "attribution": "Test",
            "license": "CC0-1.0",
            "citations": ["Test"],
        },
    )
    runner = LoaderRunner(
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        phase_run_id=RunId(uuid4()),
        scratch_dir=Path("/tmp") / f"ghsci-region-api-{uuid4()}",
        registry=loader_registry,
    )
    runner.run(
        [RegionLoader],
        sources={"region": source.id},
        params_by_role={
            "region": {
                "kind": "bounds",
                "bounds": {"bbox": [0.0, 0.0, 1.0, 1.0]},
                "feature_type_id": str(ftype.id),
            }
        },
    )


@pytest.mark.e2e
@pytest.mark.parametrize(
    "region",
    [
        {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0], "buffer_m": 0.0},
        {"kind": "wkt", "wkt": "POLYGON((0 0,1 0,1 1,0 1,0 0))", "buffer_m": 0.0},
        {"kind": "geojson", "geojson": _polygon_geojson(), "buffer_m": 0.0},
    ],
)
def test_region_preview_inline_success(
    client: TestClient, region: dict[str, Any]
) -> None:
    response = client.post("/api/v1/regions/preview", json={"region": region})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == region["kind"]
    assert body["crs"] == "EPSG:4326"
    assert body["bbox"] == [0.0, 0.0, 1.0, 1.0]
    assert body["centroid"] == [0.5, 0.5]
    assert body["area_sqkm"] > 0
    assert body["geometry_geojson"]["type"] == "Polygon"
    assert len(body["preview_hash"]) == 64


@pytest.mark.e2e
def test_region_preview_buffer_enlarges_footprint(client: TestClient) -> None:
    """``region.buffer_m`` previews the buffered acquisition footprint: a larger
    area and a wider bbox than the unbuffered region, and it perturbs the
    preview hash (so a buffer change busts a cached preview)."""
    bbox = [-15.5, 28.0, -15.3, 28.2]
    base = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "bounds", "bbox": bbox, "buffer_m": 0.0}},
    )
    buffered = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "bounds", "bbox": bbox, "buffer_m": 1600.0}},
    )

    assert base.status_code == 200, base.text
    assert buffered.status_code == 200, buffered.text
    base_body, buf_body = base.json(), buffered.json()
    assert buf_body["area_sqkm"] > base_body["area_sqkm"]
    assert buf_body["bbox"][0] < base_body["bbox"][0]
    assert buf_body["bbox"][2] > base_body["bbox"][2]
    assert buf_body["preview_hash"] != base_body["preview_hash"]


@pytest.mark.e2e
def test_region_preview_can_omit_geometry(client: TestClient) -> None:
    response = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0]},
            "include_geometry": False,
        },
    )

    assert response.status_code == 200
    assert response.json()["geometry_geojson"] is None


@pytest.mark.e2e
def test_region_preview_simplifies_returned_geometry_only(client: TestClient) -> None:
    coords = [
        [0.0, 0.0],
        [0.25, 0.01],
        [0.5, 0.0],
        [0.75, 0.01],
        [1.0, 0.0],
        [1.0, 1.0],
        [0.0, 1.0],
        [0.0, 0.0],
    ]
    response = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {
                "kind": "geojson",
                "geojson": {"type": "Polygon", "coordinates": [coords]},
            },
            "simplify_tolerance": 0.1,
        },
    )

    assert response.status_code == 200, response.text
    simplified = response.json()["geometry_geojson"]["coordinates"][0]
    assert len(simplified) < len(coords)


@pytest.mark.e2e
def test_region_preview_hash_ignores_response_shape_options(client: TestClient) -> None:
    base = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0]}},
    )
    no_geometry = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0]},
            "include_geometry": False,
        },
    )
    simplified = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0]},
            "simplify_tolerance": 0.1,
        },
    )

    assert base.status_code == 200
    assert no_geometry.status_code == 200
    assert simplified.status_code == 200
    assert base.json()["preview_hash"] == no_geometry.json()["preview_hash"]
    assert base.json()["preview_hash"] == simplified.json()["preview_hash"]


@pytest.mark.e2e
def test_region_preview_file_source_crs_and_default_source_crs(
    client: TestClient, tmp_path: Path
) -> None:
    path = tmp_path / "crsless.gpkg"
    _write_vector(path, box(0.0, 0.0, 1.0, 1.0), crs=None)

    explicit = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {
                "kind": "file",
                "path": str(path),
                "source_crs": "EPSG:4326",
                "buffer_m": 0.0,
            }
        },
    )
    via_default = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {"kind": "file", "path": str(path), "buffer_m": 0.0},
            "default_source_crs": {"id": "EPSG:4326"},
        },
    )

    assert explicit.status_code == 200, explicit.text
    assert via_default.status_code == 200, via_default.text
    assert explicit.json()["bbox"] == pytest.approx(via_default.json()["bbox"])
    assert explicit.json()["bbox"] == [0.0, 0.0, 1.0, 1.0]


@pytest.mark.e2e
def test_region_preview_embedded_file_crs_overrides_source_crs(
    client: TestClient, tmp_path: Path
) -> None:
    path = tmp_path / "declared.gpkg"
    _write_vector(path, box(0.0, 0.0, 1.0, 1.0), crs="EPSG:4326")

    response = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {
                "kind": "file",
                "path": str(path),
                "source_crs": "EPSG:3857",
                "buffer_m": 0.0,
            }
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["bbox"] == [0.0, 0.0, 1.0, 1.0]
    assert body["provenance"]["declared_file_crs"]
    assert body["provenance"]["source_crs_used"] is False


@pytest.mark.e2e
def test_region_preview_file_hash_tracks_content_in_unrestricted_mode(
    client: TestClient, tmp_path: Path
) -> None:
    path = tmp_path / "region.gpkg"
    _write_vector(path, box(0.0, 0.0, 1.0, 1.0), crs="EPSG:4326")

    first = _preview_file(client, path)
    second = _preview_file(client, path)
    path.unlink()
    _write_vector(path, box(0.0, 0.0, 2.0, 2.0), crs="EPSG:4326")
    changed = _preview_file(client, path)

    assert first["preview_hash"] == second["preview_hash"]
    assert first["preview_hash"] != changed["preview_hash"]


@pytest.mark.e2e
def test_region_preview_file_hash_tracks_content_in_uploads_mode(
    app_and_backend: tuple[Any, Any], tmp_path: Path
) -> None:
    app, _backend = app_and_backend
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    path = uploads / "region.gpkg"
    _write_vector(path, box(0.0, 0.0, 1.0, 1.0), crs="EPSG:4326")
    app.state.deployment = DeploymentConfig.model_validate(
        {"storage": {"uploads_dir": str(uploads)}}
    )
    client = TestClient(app)

    first = _preview_file(client, path)
    second = _preview_file(client, path)
    path.unlink()
    _write_vector(path, box(0.0, 0.0, 2.0, 2.0), crs="EPSG:4326")
    changed = _preview_file(client, path)

    assert first["preview_hash"] == second["preview_hash"]
    assert first["preview_hash"] != changed["preview_hash"]


@pytest.mark.e2e
def test_region_preview_rejects_invalid_and_missing_regions(
    client: TestClient, tmp_path: Path
) -> None:
    invalid_geojson = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {
                "kind": "geojson",
                "geojson": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [400000.0, 5000000.0],
                            [401000.0, 5000000.0],
                            [401000.0, 5001000.0],
                            [400000.0, 5000000.0],
                        ]
                    ],
                },
            }
        },
    )
    missing_file = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": str(tmp_path / "missing.gpkg")}},
    )

    assert invalid_geojson.status_code == 400
    assert invalid_geojson.json()["code"] == "region_resolution_failed"
    assert missing_file.status_code == 400
    assert missing_file.json()["code"] == "region_resolution_failed"


@pytest.mark.e2e
def test_region_preview_rejects_invalid_request_shapes(
    client: TestClient,
) -> None:
    malformed = client.post(
        "/api/v1/regions/preview",
        content="{",
        headers={"Content-Type": "application/json"},
    )
    unknown_kind = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "circle", "radius": 1}},
    )
    negative_simplify = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0]},
            "simplify_tolerance": -1,
        },
    )

    assert malformed.status_code == 400
    assert malformed.json()["code"] == "request_validation_failed"
    assert unknown_kind.status_code == 400
    assert unknown_kind.json()["code"] == "request_validation_failed"
    assert negative_simplify.status_code == 400
    assert negative_simplify.json()["code"] == "request_validation_failed"


@pytest.mark.e2e
def test_region_preview_custom_validator_error_is_400_not_500(
    client: TestClient,
) -> None:
    # A custom Pydantic validator (bbox ordering) raises ValueError, which lands
    # in the error's ``ctx``. The handler must drop that non-serializable object
    # and still return a clean 400 — not a 500 from a JSON-encode failure.
    resp = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "bounds", "bbox": [0.0, 0.0, 0.0, 0.0]}},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "request_validation_failed"


@pytest.mark.e2e
def test_region_preview_unparseable_wkt_is_400_not_500(client: TestClient) -> None:
    # Bad WKT raises a raw shapely GEOSException deep in resolve_roi; the roi layer
    # must surface it as a ValueError so it becomes a clean region_resolution_failed.
    resp = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "wkt", "wkt": "NOT WKT"}},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "region_resolution_failed"


@pytest.mark.e2e
def test_region_preview_rejects_unreadable_file_as_region_resolution_error(
    client: TestClient, tmp_path: Path
) -> None:
    path = tmp_path / "not-a-vector.gpkg"
    path.write_text("not a geopackage", encoding="utf-8")

    response = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": str(path)}},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "region_resolution_failed"


@pytest.mark.e2e
def test_region_preview_where_comparing_unlike_types_is_400(
    client: TestClient, tmp_path: Path
) -> None:
    path = tmp_path / "pop.gpkg"
    gpd.GeoDataFrame(
        [{"pop": 10}], geometry=[box(0.0, 0.0, 1.0, 1.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG")

    response = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": str(path), "where": "pop > 'x'"}},
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "region_resolution_failed"
    assert "ROI: where filter" in response.json()["detail"]


@pytest.mark.e2e
def test_region_preview_where_on_an_unknown_column_is_400(
    client: TestClient, tmp_path: Path
) -> None:
    path = tmp_path / "pop.gpkg"
    gpd.GeoDataFrame(
        [{"pop": 10}], geometry=[box(0.0, 0.0, 1.0, 1.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG")

    response = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": str(path), "where": "missing == 1"}},
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "region_resolution_failed"
    assert "It has: pop." in response.json()["detail"]


@pytest.mark.e2e
def test_region_preview_respects_uploads_dir_sandbox(
    app_and_backend: tuple[Any, Any], tmp_path: Path
) -> None:
    app, _backend = app_and_backend
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    outside = tmp_path / "outside.gpkg"
    _write_vector(outside, box(0.0, 0.0, 1.0, 1.0), crs="EPSG:4326")
    app.state.deployment = DeploymentConfig.model_validate(
        {"storage": {"uploads_dir": str(uploads)}}
    )

    response = TestClient(app).post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": str(outside)}},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "region_resolution_failed"


@pytest.mark.e2e
def test_region_preview_uploads_mode_rejects_sidecar_vector_format(
    app_and_backend: tuple[Any, Any], tmp_path: Path
) -> None:
    app, _backend = app_and_backend
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    shp = uploads / "region.shp"
    shp.write_bytes(b"placeholder")
    app.state.deployment = DeploymentConfig.model_validate(
        {"storage": {"uploads_dir": str(uploads)}}
    )

    response = TestClient(app).post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": str(shp)}},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "region_resolution_failed"
    assert "single-file vector formats" in response.json()["detail"]


@pytest.mark.e2e
def test_place_resolve_returns_pinned_identity(
    app_and_backend: tuple[Any, Any],
) -> None:
    app, _backend = app_and_backend
    fake = FakeGeocodingService(
        make_geocode_result(display_name="Las Palmas", osm_type="relation", osm_id=456)
    )
    app.state.geocoder = fake

    response = TestClient(app).post(
        "/api/v1/regions/place/resolve",
        json={"query": "Las Palmas", "country_code": "ES"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["display_name"] == "Las Palmas"
    assert body["osm_type"] == "relation"
    assert body["osm_id"] == 456
    # `region` is ready to persist AS IS — including the buffer it was resolved
    # at, so a client never has to merge it back in from its own state.
    assert body["region"] == {
        "kind": "place",
        "query": "Las Palmas",
        "country_code": "ES",
        "osm_type": "relation",
        "osm_id": 456,
        "buffer_m": 1600.0,
    }
    assert RegionFromPlace.model_validate(body["region"]).osm_id == 456
    assert body["geometry_geojson"]["type"] == "Polygon"
    assert fake.calls == [
        {
            "query": "Las Palmas",
            "country_code": "ES",
            "which_result": None,
            "osm_type": None,
            "osm_id": None,
        }
    ]


@pytest.mark.e2e
def test_place_resolve_pinned_lookup_and_error_surface(
    app_and_backend: tuple[Any, Any],
) -> None:
    from ghsci.geocoding import GeocodingNotFound

    app, _backend = app_and_backend
    fake = FakeGeocodingService()
    app.state.geocoder = fake
    pinned = TestClient(app).post(
        "/api/v1/regions/place/resolve",
        json={
            "query": "Las Palmas",
            "osm_type": "relation",
            "osm_id": 456,
            "include_geometry": False,
        },
    )
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["geometry_geojson"] is None
    assert fake.calls[-1]["osm_type"] == "relation"
    assert fake.calls[-1]["osm_id"] == 456

    app.state.geocoder = FakeGeocodingService(error=GeocodingNotFound("not found"))
    unresolved = TestClient(app).post(
        "/api/v1/regions/place/resolve", json={"query": "Nowhere"}
    )
    assert unresolved.status_code == 400
    assert unresolved.json()["code"] == "region_resolution_failed"


@pytest.mark.e2e
def test_region_preview_place_uses_geocoder(
    app_and_backend: tuple[Any, Any],
) -> None:
    app, _backend = app_and_backend
    fake = FakeGeocodingService(make_geocode_result(display_name="Preview Place"))
    app.state.geocoder = fake

    response = TestClient(app).post(
        "/api/v1/regions/preview",
        json={
            "region": {
                "kind": "place",
                "query": "Preview Place",
                "country_code": "ES",
            }
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "place"
    assert body["provenance"]["display_name"] == "Preview Place"
    assert fake.calls == [
        {
            "query": "Preview Place",
            "country_code": "ES",
            "which_result": None,
            "osm_type": None,
            "osm_id": None,
        }
    ]


@pytest.mark.e2e
def test_place_resolve_reuses_app_region_geocoder(
    app_and_backend: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import ghsci.geocoding.nominatim as nominatim
    import ghsci.geocoding.provider as provider
    from ghsci.geocoding import GeocodeResult, GeocodeSearchResult

    app, _backend = app_and_backend

    class RecordingGeocoder:
        instances: list[RecordingGeocoder] = []

        def __init__(self, **_kwargs: Any) -> None:
            self.calls: list[str] = []
            self.instances.append(self)

        def geocode(self, query: str, **_kwargs: Any) -> GeocodeResult:
            self.calls.append(query)
            return make_geocode_result(display_name=query)

        def search(self, query: str, **_kwargs: Any) -> GeocodeSearchResult:
            self.calls.append(query)
            return GeocodeSearchResult()

    monkeypatch.setattr(nominatim, "NominatimGeocoder", RecordingGeocoder)
    monkeypatch.setattr(provider, "NominatimGeocoder", RecordingGeocoder)
    monkeypatch.setattr(provider, "_REGION_GEOCODER", None)
    monkeypatch.setattr(provider, "_REGION_GEOCODER_KEY", None)
    client = TestClient(app)

    first = client.post("/api/v1/regions/place/resolve", json={"query": "One"})
    second = client.post("/api/v1/regions/place/resolve", json={"query": "Two"})

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert len(RecordingGeocoder.instances) == 1
    assert app.state.region_geocoder is RecordingGeocoder.instances[0]
    assert RecordingGeocoder.instances[0].calls == ["One", "Two"]


@pytest.mark.e2e
def test_place_resolve_injected_geocoder_overrides_region_geocoder(
    app_and_backend: tuple[Any, Any],
) -> None:
    app, _backend = app_and_backend
    singleton = FakeGeocodingService(make_geocode_result(display_name="singleton"))
    injected = FakeGeocodingService(make_geocode_result(display_name="injected"))
    app.state.region_geocoder = singleton
    app.state.geocoder = injected

    response = TestClient(app).post(
        "/api/v1/regions/place/resolve", json={"query": "Las Palmas"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["display_name"] == "injected"
    assert injected.calls
    assert singleton.calls == []


@pytest.mark.e2e
def test_place_resolve_invalid_osm_type_fails_request_validation(
    client: TestClient,
) -> None:
    response = client.post(
        "/api/v1/regions/place/resolve",
        json={"query": "Las Palmas", "osm_type": "boundary", "osm_id": 456},
    )

    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "request_validation_failed"
    assert "osm_type" in str(body["context"]["errors"])


@pytest.mark.e2e
def test_place_resolve_malformed_json_returns_problem_json(client: TestClient) -> None:
    response = client.post(
        "/api/v1/regions/place/resolve",
        content="{",
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == "request_validation_failed"


@pytest.mark.e2e
def test_project_current_region_get_and_etag(
    app_and_backend: tuple[Any, Any],
) -> None:
    app, backend = app_and_backend
    project_id = ProjectId(uuid4())
    seed_project(app.state.control_plane.project_config, project_id, _project_config())
    _seed_current_region(backend, project_id)
    client = TestClient(app)

    initial = client.get(f"/api/v1/projects/{project_id}/region")
    assert initial.status_code == 200, initial.text
    body = initial.json()
    assert body["kind"] == "bounds"
    assert body["geometry_geojson"]["type"] == "Polygon"
    assert body["feature_id"]
    etag = initial.headers["etag"]

    no_geometry = client.get(
        f"/api/v1/projects/{project_id}/region",
        params={"include_geometry": "false"},
    )
    assert no_geometry.status_code == 200
    assert no_geometry.json()["geometry_geojson"] is None

    cached = client.get(
        f"/api/v1/projects/{project_id}/region", headers={"If-None-Match": etag}
    )
    assert cached.status_code == 304
    assert cached.headers["etag"] == etag


@pytest.mark.e2e
def test_project_current_region_404_before_region_exists(
    app_and_backend: tuple[Any, Any],
) -> None:
    app, backend = app_and_backend
    project_id = ProjectId(uuid4())
    seed_project(app.state.control_plane.project_config, project_id, _project_config())

    response = TestClient(app).get(f"/api/v1/projects/{project_id}/region")

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


@pytest.mark.e2e
def test_project_current_region_404_for_unknown_project(client: TestClient) -> None:
    response = client.get(f"/api/v1/projects/{uuid4()}/region")

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


@pytest.mark.e2e
def test_region_preview_uses_roi_layer_not_region_loader(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ghsci.api.region_service as service
    from ghsci.roi import ROI

    calls: list[Any] = []

    def fake_resolve_roi(
        spec: Any,
        *,
        geocoder: Any = None,
        buffer_m: float | None = None,
        buffer_crs: str | None = None,
    ) -> ROI:
        calls.append((spec, geocoder))
        return ROI(geometry=box(0.0, 0.0, 1.0, 1.0), provenance={"source_kind": "x"})

    monkeypatch.setattr(service, "resolve_roi", fake_resolve_roi)

    response = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0]}},
    )

    assert response.status_code == 200
    assert len(calls) == 1


@pytest.mark.e2e
def test_config_validate_remains_full_project_validation(client: TestClient) -> None:
    response = client.post(
        "/api/v1/config/validate",
        json=_project_config().model_dump(mode="json"),
    )

    assert response.status_code == 200
    assert response.json()["codename"] == "atlas"


@pytest.mark.e2e
def test_place_search_returns_pickable_candidates(
    app_and_backend: tuple[Any, Any],
) -> None:
    """The picker's read: names and pins, no authoritative geometry."""

    from ghsci.geocoding import GeocodeCandidate, GeocodeSearchResult

    app, _backend = app_and_backend
    square = {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [0.0, 1.0], [1.0, 1.0], [1.0, 0.0], [0.0, 0.0]]],
    }
    fake = FakeGeocodingService(
        search_result=GeocodeSearchResult(
            candidates=(
                GeocodeCandidate(
                    display_name="Las Palmas de Gran Canaria, Canarias, España",
                    osm_type="relation",
                    osm_id=6543210,
                    country_code="ES",
                    place_type="administrative",
                    bbox=(-15.5, 28.0, -15.3, 28.2),
                    geojson_geometry=square,
                ),
            ),
            filtered_out=2,
        )
    )
    app.state.geocoder = fake

    response = TestClient(app).post(
        "/api/v1/regions/place/search",
        json={"query": "Las Palmas", "country_code": "ES", "limit": 7},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["filtered_out"] == 2
    candidate = body["candidates"][0]
    assert candidate["osm_type"] == "relation"
    assert candidate["osm_id"] == 6543210
    assert candidate["place_type"] == "administrative"
    assert candidate["bbox"] == [-15.5, 28.0, -15.3, 28.2]
    # The country is what lets a row be told from its namesake abroad, so it has
    # to survive the mapping out of the port as well as into it.
    assert candidate["country_code"] == "ES"
    # And both request fields have to REACH the geocoder. Without this the bias
    # and the bound can quietly stop being applied: a project scoped to ES
    # searching "Springfield" would get Illinois, with nothing red.
    assert fake.calls == [
        {"search_query": "Las Palmas", "country_code": "ES", "limit": 7}
    ]
    # An area to disambiguate by, measured the same way the study area will be.
    assert candidate["area_sqkm"] > 0
    # No geometry: a candidate is chosen, then resolved by its pin.
    assert "geojson_geometry" not in candidate


@pytest.mark.e2e
def test_place_search_no_match_is_an_empty_result_not_an_error(
    app_and_backend: tuple[Any, Any],
) -> None:
    """A picker calls this per keystroke; "still typing" must not be a 4xx."""

    from ghsci.geocoding import GeocodeSearchResult

    app, _backend = app_and_backend
    app.state.geocoder = FakeGeocodingService(search_result=GeocodeSearchResult())

    response = TestClient(app).post(
        "/api/v1/regions/place/search", json={"query": "qqqqqq"}
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"candidates": [], "filtered_out": 0}


@pytest.mark.e2e
def test_place_search_rejects_a_too_short_query(
    app_and_backend: tuple[Any, Any],
) -> None:
    app, _backend = app_and_backend
    app.state.geocoder = FakeGeocodingService()

    response = TestClient(app).post(
        "/api/v1/regions/place/search", json={"query": "La"}
    )

    # The app's shared RFC-9457 mapping: a body that fails validation is a 400
    # carrying field-level errors, which is what the client renders.
    assert response.status_code == 400, response.text
    body = response.json()
    assert body["code"] == "request_validation_failed"
    assert body["context"]["errors"][0]["loc"] == ["body", "query"]


@pytest.mark.e2e
def test_place_search_reports_an_unreachable_geocoder_as_retryable(
    app_and_backend: tuple[Any, Any],
) -> None:
    """503 + Retry-After, not the 400 every other region failure collapses into:
    the client's retry policy skips 4xx, so an outage would otherwise surface as
    a permanent "no results" carrying a raw upstream URL."""

    from ghsci.geocoding import GeocodingUnavailable

    app, _backend = app_and_backend
    app.state.geocoder = FakeGeocodingService(
        error=GeocodingUnavailable("Nominatim unreachable after 4 attempts")
    )

    response = TestClient(app).post(
        "/api/v1/regions/place/search", json={"query": "Las Palmas"}
    )

    assert response.status_code == 503, response.text
    assert response.json()["code"] == "geocoder_unavailable"
    assert response.headers["Retry-After"] == "2"


@pytest.mark.e2e
def test_preview_reports_boundary_and_buffered_areas_apart(
    app_and_backend: tuple[Any, Any],
) -> None:
    """`area_sqkm` frames the map (buffered); `boundary_area_sqkm` is what the
    study area IS. Quoting one for the other is the defect this field closes."""

    app, _backend = app_and_backend
    client = TestClient(app)
    region = {"kind": "bounds", "bbox": [-15.5, 28.0, -15.3, 28.2]}

    buffered = client.post(
        "/api/v1/regions/preview", json={"region": {**region, "buffer_m": 5000}}
    ).json()
    unbuffered = client.post(
        "/api/v1/regions/preview", json={"region": {**region, "buffer_m": 0}}
    ).json()

    assert buffered["area_sqkm"] > buffered["boundary_area_sqkm"]
    assert buffered["boundary_area_sqkm"] == pytest.approx(
        unbuffered["boundary_area_sqkm"]
    )
    assert unbuffered["area_sqkm"] == pytest.approx(unbuffered["boundary_area_sqkm"])


@pytest.mark.e2e
def test_place_resolve_describes_the_same_footprint_as_preview(
    app_and_backend: tuple[Any, Any],
) -> None:
    """A resolve must be substitutable for a preview of the same region — that
    equivalence is what lets a client reuse it instead of asking twice."""

    app, _backend = app_and_backend
    app.state.geocoder = FakeGeocodingService(
        make_geocode_result(display_name="Las Palmas", osm_type="relation", osm_id=456)
    )

    body = (
        TestClient(app)
        .post(
            "/api/v1/regions/place/resolve",
            json={"query": "Las Palmas", "buffer_m": 5000},
        )
        .json()
    )

    preview = (
        TestClient(app)
        .post(
            "/api/v1/regions/preview",
            json={
                "region": {
                    "kind": "place",
                    "query": "Las Palmas",
                    "osm_type": "relation",
                    "osm_id": 456,
                    "buffer_m": 5000,
                },
                "include_geometry": True,
                "derive_country_code": False,
            },
        )
        .json()
    )

    assert body["buffer_geojson"] is not None
    assert body["area_sqkm"] > body["boundary_area_sqkm"]
    assert body["region"]["buffer_m"] == 5000

    # The actual claim. PR 3 seeds this response straight into the preview
    # query's cache, so any field the two compute differently becomes a footprint
    # the display query shows and the preview endpoint would never return.
    for field in ("area_sqkm", "boundary_area_sqkm"):
        assert body[field] == pytest.approx(preview[field]), field
    for field in ("bbox", "centroid", "geometry_geojson", "buffer_geojson"):
        assert body[field] == preview[field], field
    # `preview_hash` is deliberately NOT compared: each endpoint keys its own
    # identity (resolve hashes its request model, preview hashes region + CRS +
    # file digest), and only preview's is a cache key. Equal footprints, separate
    # identities.
    assert body["preview_hash"] != preview["preview_hash"]


@pytest.mark.e2e
def test_region_preview_where_that_is_not_a_condition_is_400(
    client: TestClient, tmp_path: Path
) -> None:
    path = tmp_path / "pop.gpkg"
    gpd.GeoDataFrame(
        [{"pop": 10}], geometry=[box(0.0, 0.0, 1.0, 1.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG")

    response = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": str(path), "where": "pop"}},
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "region_resolution_failed"
    assert "ROI: where filter" in response.json()["detail"]


@pytest.mark.e2e
def test_region_preview_where_joining_comparisons_with_bit_operators_loads(
    client: TestClient, tmp_path: Path
) -> None:
    """pandas reads ``a == 1 & b == 2`` as ``(a == 1) & (b == 2)``."""
    path = tmp_path / "ab.gpkg"
    gpd.GeoDataFrame(
        [{"a": 1, "b": 2}, {"a": 1, "b": 3}],
        geometry=[box(0.0, 0.0, 1.0, 1.0), box(5.0, 5.0, 6.0, 6.0)],
        crs="EPSG:4326",
    ).to_file(path, driver="GPKG")

    response = client.post(
        "/api/v1/regions/preview",
        json={
            "region": {
                "kind": "file",
                "path": str(path),
                "where": "a == 1 & b == 2",
                "buffer_m": 0.0,
            }
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["bbox"] == [0.0, 0.0, 1.0, 1.0]


@pytest.mark.e2e
@pytest.mark.parametrize(
    "where", ["kind is None", "kind is not None", "flag and 3", "code | 1"]
)
def test_region_preview_where_pandas_cannot_evaluate_is_400(
    client: TestClient, tmp_path: Path, where: str
) -> None:
    path = tmp_path / "ops.gpkg"
    gpd.GeoDataFrame(
        [{"kind": "a", "flag": 1, "code": 3}],
        geometry=[box(0.0, 0.0, 1.0, 1.0)],
        crs="EPSG:4326",
    ).to_file(path, driver="GPKG")

    response = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": str(path), "where": where}},
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "region_resolution_failed"
    assert "ROI: where filter" in response.json()["detail"]


@pytest.mark.e2e
def test_region_preview_of_a_file_with_no_geometry_is_400(
    client: TestClient, tmp_path: Path
) -> None:
    import pandas as pd
    import pyogrio

    path = tmp_path / "table.gpkg"
    pyogrio.write_dataframe(pd.DataFrame({"a": [1]}), path, driver="GPKG")

    response = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": str(path)}},
    )

    assert response.status_code == 400, response.text
    assert response.json()["code"] == "region_resolution_failed"
    assert "no geometry" in response.json()["detail"]
