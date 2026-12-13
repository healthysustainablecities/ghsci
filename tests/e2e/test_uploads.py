"""Tier 5 — file-upload endpoint (`POST /api/v1/uploads`).

Covers the authoritative server-side constraints (type + size + profile) and the
round-trip into a file-kind region preview. Built against
``create_app_from_deployment`` so a real ``uploads_dir`` + the body-size
middleware are bound.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.app import create_app_from_deployment
from ghsci.settings import DeploymentConfig
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane

_GEOJSON = json.dumps(
    {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [-15.5, 28.0],
                            [-15.3, 28.0],
                            [-15.3, 28.2],
                            [-15.5, 28.2],
                            [-15.5, 28.0],
                        ]
                    ],
                },
            }
        ],
    }
).encode()


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
                # The host's free space must not decide these tests.
                "uploads_reserve_bytes": 0,
            },
            "server": {"body_size_limit_mb": 10},
        }
    )
    app = create_app_from_deployment(deployment)
    with TestClient(app) as c:
        yield c


def _upload(
    client: TestClient, name: str, content: bytes, kind: str = "region_boundary"
):
    return client.post(
        f"/api/v1/uploads?kind={kind}",
        files={"file": (name, content, "application/octet-stream")},
    )


@pytest.mark.e2e
def test_valid_geojson_upload(client: TestClient, tmp_path: Path) -> None:
    resp = _upload(client, "boundary.geojson", _GEOJSON)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "region_boundary"
    assert body["size_bytes"] == len(_GEOJSON)
    stored = Path(body["path"])
    assert stored.exists()
    assert stored.parent == (tmp_path / "uploads").resolve()
    assert stored.suffix == ".geojson"  # server-chosen uuid name + ext


@pytest.mark.e2e
def test_bad_extension_rejected(client: TestClient) -> None:
    resp = _upload(client, "boundary.txt", b"nope")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "upload_rejected"


@pytest.mark.e2e
def test_unknown_kind_rejected(client: TestClient) -> None:
    resp = _upload(client, "boundary.geojson", _GEOJSON, kind="not_a_profile")
    assert resp.status_code == 400
    assert resp.json()["code"] == "upload_rejected"


@pytest.mark.e2e
def test_oversize_rejected_413(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.api import upload_profiles

    tiny = upload_profiles.UPLOAD_PROFILES["region_boundary"].model_copy(
        update={"max_size_bytes": 10}
    )
    monkeypatch.setitem(upload_profiles.UPLOAD_PROFILES, "region_boundary", tiny)
    resp = _upload(client, "boundary.geojson", b"x" * 50)
    assert resp.status_code == 413, resp.text
    assert resp.json()["code"] == "payload_too_large"


@pytest.mark.e2e
def test_large_upload_bypasses_body_size_guard(tmp_path: Path) -> None:
    """A file larger than the body-size limit still uploads — the route is
    exempt from BodySizeLimitMiddleware and self-enforces the profile cap."""
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
                # The host's free space must not decide these tests.
                "uploads_reserve_bytes": 0,
            },
            "server": {"body_size_limit_mb": 1},  # 1 MiB body guard
        }
    )
    with TestClient(create_app_from_deployment(deployment)) as c:
        big = b'{"x":"' + b"A" * (1_300_000) + b'"}'  # ~1.3 MiB > 1 MiB guard
        resp = _upload(c, "boundary.geojson", big)
        assert resp.status_code == 200, resp.text  # not 413 from the middleware


@pytest.mark.e2e
def test_uploads_disabled_without_uploads_dir(tmp_path: Path) -> None:
    """No deployment bound (e.g. create_app for tests) → uploads disabled."""
    with (
        duckdb_backend(tmp_path) as backend,
        TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        ) as c,
    ):
        resp = _upload(c, "boundary.geojson", _GEOJSON)
        assert resp.status_code == 400
        assert "UPLOADS_DIR" in resp.json()["detail"]


@pytest.mark.e2e
def test_profiles_endpoint(client: TestClient) -> None:
    resp = client.get("/api/v1/uploads/profiles")
    assert resp.status_code == 200, resp.text
    profiles = resp.json()
    region = profiles["region_boundary"]
    assert ".geojson" in region["accept"]
    assert region["max_size_bytes"] > 0
    # OSM PBF profile is published with its own (larger) ceiling.
    osm = profiles["osm_pbf"]
    assert ".pbf" in osm["accept"]
    assert osm["max_size_bytes"] >= region["max_size_bytes"]
    # GTFS feeds are uploaded as .zip under their own profile.
    gtfs = profiles["gtfs_zip"]
    assert ".zip" in gtfs["accept"]
    assert gtfs["max_size_bytes"] > 0
    image = profiles["report_image"]
    assert set(image["accept"].split(",")) == {".jpeg", ".jpg", ".png"}


@pytest.mark.e2e
def test_osm_pbf_upload_accepts_pbf(client: TestClient, tmp_path: Path) -> None:
    resp = _upload(
        client, "canary-islands.osm.pbf", b"\x10\x00pbf-bytes", kind="osm_pbf"
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "osm_pbf"
    stored = Path(body["path"])
    assert stored.exists()
    # Path.suffix of "*.osm.pbf" is ".pbf"; the server-chosen name keeps it.
    assert stored.suffix == ".pbf"


@pytest.mark.e2e
def test_osm_pbf_rejects_non_pbf(client: TestClient) -> None:
    resp = _upload(client, "boundary.geojson", _GEOJSON, kind="osm_pbf")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "upload_rejected"


@pytest.mark.e2e
def test_gtfs_zip_upload_accepts_zip(client: TestClient, tmp_path: Path) -> None:
    feed = io.BytesIO()
    with zipfile.ZipFile(feed, "w") as zf:
        zf.writestr("stops.txt", "stop_id,stop_lat,stop_lon\n1,28.1,-15.4\n")
    resp = _upload(client, "tfl-gtfs.zip", feed.getvalue(), kind="gtfs_zip")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "gtfs_zip"
    stored = Path(body["path"])
    assert stored.exists()
    assert stored.suffix == ".zip"


@pytest.mark.e2e
@pytest.mark.parametrize(
    ("name", "content"),
    [("hero.jpg", b"\xff\xd8\xff\xe0jpeg"), ("hero.png", b"\x89PNG\r\n\x1a\npng")],
)
def test_report_image_upload_accepts_jpeg_and_png(
    client: TestClient, name: str, content: bytes
) -> None:
    resp = _upload(client, name, content, kind="report_image")
    assert resp.status_code == 200, resp.text
    stored = Path(resp.json()["path"])
    assert stored.read_bytes() == content


@pytest.mark.e2e
def test_report_image_content_must_match(client: TestClient, tmp_path: Path) -> None:
    """A file named .jpg whose bytes are not an image is refused, and not kept."""
    resp = _upload(client, "hero.jpg", b"<svg onload=alert(1)>", kind="report_image")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "upload_rejected"
    assert not list((tmp_path / "uploads").rglob("*.jpg"))


@pytest.mark.e2e
def test_gtfs_zip_rejects_non_zip(client: TestClient) -> None:
    resp = _upload(client, "feed.geojson", _GEOJSON, kind="gtfs_zip")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "upload_rejected"


@pytest.mark.e2e
def test_upload_then_file_region_preview(client: TestClient) -> None:
    """The whole point: upload a boundary, then preview it as a file region."""
    path = _upload(client, "boundary.geojson", _GEOJSON).json()["path"]
    resp = client.post(
        "/api/v1/regions/preview",
        json={"region": {"kind": "file", "path": path}, "include_geometry": True},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "file"
    assert body["area_sqkm"] > 0
    assert body["geometry_geojson"]["type"] in ("Polygon", "MultiPolygon")
