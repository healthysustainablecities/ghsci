"""Tier 1: an uploaded file's content is checked before GDAL opens it.

GDAL picks its driver from the content, not from the name, and several formats
name other files or addresses, which GDAL then opens. ``stage_source_file``
copies every user file before any reader sees it, so it checks the copy; the
upload route makes the same check to refuse the file at once.
"""

from __future__ import annotations

import json
import os
import sqlite3  # noqa: TID251 — builds a hostile GeoPackage
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pyogrio
import pytest
import rasterio
from fastapi import FastAPI
from fastapi.testclient import TestClient
from rasterio.errors import RasterioError
from rasterio.transform import from_origin
from shapely.geometry import Point, box

import ghsci
from ghsci.api.errors import ProblemError, problem_error_handler
from ghsci.api.routes import uploads
from ghsci.bundled_data import example_asset_paths
from ghsci.orchestration.resolver import validate_static_apply_config
from ghsci.settings import DeploymentConfig
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.testing import make_population_source, make_project_config
from ghsci.uploads import (
    RASTER_EXTENSIONS,
    SINGLE_FILE_VECTOR_EXTENSIONS,
    content_problem,
    stage_source_file,
)

pytestmark = pytest.mark.unit

_POINT = {"type": "Point", "coordinates": [1.0, 2.0]}

_LISTENER = """
import http.server, sys
log = open(sys.argv[1], "a", buffering=1)
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        log.write(self.path + "\\n")
        self.send_response(404)
        self.end_headers()
    do_HEAD = do_GET
    def log_message(self, *_a):
        pass
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
print(server.server_port, flush=True)
server.serve_forever()
"""

Listener = tuple[str, Callable[[], list[str]]]


@pytest.fixture
def listener(tmp_path: Path) -> Iterator[Listener]:
    """``(url, hits)``: a request logger in its own process. Not a thread:
    pyogrio can hold the GIL while GDAL waits for the answer."""
    log = tmp_path / "hits.log"
    log.touch()
    process = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", _LISTENER, str(log)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    port = int(process.stdout.readline())
    yield f"http://127.0.0.1:{port}/x", lambda: log.read_text().split()
    process.kill()
    process.wait()


@pytest.fixture
def upload_root(tmp_path: Path) -> Path:
    root = tmp_path / "up"
    root.mkdir()
    return root


@pytest.fixture
def client(tmp_path: Path, upload_root: Path) -> TestClient:
    app = FastAPI()
    app.include_router(uploads.router)
    app.add_exception_handler(ProblemError, problem_error_handler)
    app.state.deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(upload_root),
                "uploads_reserve_bytes": 0,
            }
        }
    )
    return TestClient(app)


def _write(directory: Path, name: str, data: bytes) -> Path:
    path = directory / name
    path.write_bytes(data)
    return path


def _collection(**top: Any) -> dict[str, Any]:
    feature = {"type": "Feature", "properties": {"a": 1}, "geometry": _POINT}
    return {"type": "FeatureCollection", "features": [feature], **top}


def _crs(crs: Any) -> bytes:
    return json.dumps(_collection(crs=crs)).encode()


def _refused_everywhere(
    client: TestClient, tmp_path: Path, name: str, data: bytes
) -> None:
    """Refused at the upload, and when a file stored before the check existed is
    staged; neither leaves a copy."""
    kind = (
        "population_raster"
        if Path(name).suffix in RASTER_EXTENSIONS
        else "region_boundary"
    )
    root = tmp_path / "up"
    posted = client.post(f"/api/v1/uploads?kind={kind}", files={"file": (name, data)})
    assert posted.status_code == 400, posted.text
    assert posted.json()["code"] == "upload_rejected"
    assert list(root.iterdir()) == []

    with pytest.raises(UnresolvableConfigError):
        stage_source_file(
            str(_write(root, name, data)),
            uploads_dir=root,
            staging_dir=tmp_path / "stage",
            max_size_bytes=None,
        )
    assert list((tmp_path / "stage").iterdir()) == []


# --- vector files -----------------------------------------------------------


def _pointer(target: Path) -> bytes:
    return (
        "<OGRVRTDataSource><OGRVRTLayer name='private'>"
        f"<SrcDataSource>{target}</SrcDataSource>"
        "<GeometryType>wkbPoint</GeometryType><LayerSRS>EPSG:4326</LayerSRS>"
        "<GeometryField encoding='WKT' field='wkt'/>"
        "</OGRVRTLayer></OGRVRTDataSource>"
    ).encode()


def _read_without_ghsci(path: Path) -> str:
    """What GDAL makes of the file in a process that never imported ``ghsci``,
    whose package root turns off the drivers that follow pointers."""
    ours = ("GDAL_SKIP", "SPATIALITE_LOAD")
    code = "import sys, pyogrio; print(pyogrio.read_dataframe(sys.argv[1]).to_csv())"
    return subprocess.run(
        [sys.executable, "-I", "-c", code, str(path)],
        env={k: v for k, v in os.environ.items() if k not in ours},
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _pointers(private: Path) -> dict[str, tuple[str, bytes]]:
    """``(suffix, content)`` of files that GDAL reads as ``private``. The last
    ones open as their extension says, so the first bytes do not give them away."""
    pointer = _pointer(private)
    command = f"gdal vector pipeline ! read {private}"
    return {
        **{f"plain{s}": (s, pointer) for s in sorted(SINGLE_FILE_VECTOR_EXTENSIONS)},
        "in-a-json-value": (".geojson", json.dumps({"a": pointer.decode()}).encode()),
        "a-command": (
            ".json",
            json.dumps({"type": "gdal_streamed_alg", "command_line": command}).encode(),
        ),
        "after-an-fgb-signature": (".fgb", b"fgb\x03fgb\x01" + pointer),
    }


@pytest.mark.parametrize("name", sorted(_pointers(Path())))
def test_a_file_that_points_at_another_file_is_refused(
    name: str, client: TestClient, tmp_path: Path
) -> None:
    private = _write(tmp_path, "private.csv", b'name,wkt\nsecret,"POINT(1 2)"\n')
    suffix, data = _pointers(private)[name]
    direct = _write(tmp_path, f"direct{suffix}", data)
    assert "secret" in _read_without_ghsci(direct)  # the case is live
    # Not even without the check: no driver, or one that finds no layer.
    with pytest.raises((pyogrio.errors.DataSourceError, IndexError)):
        pyogrio.read_dataframe(direct)
    _refused_everywhere(client, tmp_path, f"a{suffix}", data)


@pytest.mark.parametrize("disguised", [False, True])
@pytest.mark.timeout(30)
def test_a_geopackage_that_brings_a_query_is_refused(
    disguised: bool, client: TestClient, tmp_path: Path
) -> None:
    """One that never ends, over a table that SpatiaLite would fill from a file."""
    private = _write(tmp_path, "private.csv", b"name\nsecret\n")
    path = tmp_path / "direct.gpkg"
    frame = gpd.GeoDataFrame({"name": ["x"]}, geometry=[box(1, 1, 2, 2)], crs=4326)
    frame.to_file(path, layer="real")
    db = sqlite3.connect(path)
    db.executescript(
        "PRAGMA foreign_keys=off; PRAGMA writable_schema=on;"
        "INSERT INTO sqlite_master VALUES ('table', 'w', 'w', 0, 'CREATE VIRTUAL "
        f'TABLE w USING VirtualText("{private}", "UTF-8", 1)\');'
        "CREATE VIEW v AS WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 "
        "FROM n) SELECT i AS fid, geom, (SELECT name FROM w) AS name FROM n, real;"
        "UPDATE gpkg_contents SET table_name = 'v', identifier = 'v';"
        "UPDATE gpkg_geometry_columns SET table_name = 'v';"
    )
    if disguised:
        db.executescript(
            "PRAGMA writable_schema=on;"
            "UPDATE sqlite_master SET type = 'table' WHERE name = 'v';"
        )
    db.close()
    _refused_everywhere(client, tmp_path, "a.gpkg", path.read_bytes())


def _gdal_geopackage(tmp_path: Path, *statements: str) -> Path:
    """A GeoPackage as GDAL writes it, spatial index included, then altered."""
    path = tmp_path / "direct.gpkg"
    frame = gpd.GeoDataFrame({"name": ["x"]}, geometry=[box(1, 1, 2, 2)], crs=4326)
    frame.to_file(path, layer="real")
    db = sqlite3.connect(path)
    for statement in statements:
        db.execute(statement)
    db.commit()
    db.close()
    return path


def test_a_geopackage_with_a_spatial_index_is_accepted(tmp_path: Path) -> None:
    """GDAL's own spatial index is a virtual table: the rule must not refuse
    every GeoPackage anybody has."""
    path = _gdal_geopackage(tmp_path)
    kinds = pyogrio.read_dataframe(
        path,
        sql="SELECT name, type FROM pragma_table_list WHERE name LIKE 'rtree%'",
        read_geometry=False,
    )
    assert dict(zip(kinds["name"], kinds["type"], strict=True)) == {
        "rtree_real_geom": "virtual",
        "rtree_real_geom_node": "shadow",
        "rtree_real_geom_parent": "shadow",
        "rtree_real_geom_rowid": "shadow",
    }

    assert content_problem(path) is None


@pytest.mark.parametrize(
    "statements",
    [
        # A table some other code supplies. Which code depends on what the
        # process has loaded, so none is let through.
        ("CREATE VIRTUAL TABLE t USING fts5(x)",),
        # The words of a spatial index, in a comment and in a string.
        ("CREATE VIRTUAL TABLE t /* USING rtree */ USING fts5(x)",),
        ('CREATE VIRTUAL TABLE t USING fts5("USING rtree(id, a, b)")',),
        # An ordinary table named like the part a spatial index keeps.
        ("CREATE TABLE t_node (x)", "CREATE VIRTUAL TABLE t USING fts5(x)"),
    ],
    ids=["foreign", "comment", "string", "lookalike"],
)
def test_a_geopackage_with_a_foreign_virtual_table_is_refused(
    statements: tuple[str, ...], client: TestClient, tmp_path: Path
) -> None:
    path = _gdal_geopackage(tmp_path, *statements)
    _refused_everywhere(client, tmp_path, "a.gpkg", path.read_bytes())


def test_the_operator_s_own_skipped_drivers_are_kept() -> None:
    src = str(Path(ghsci.__file__).parents[1])
    code = "import os, ghsci; print(os.environ['GDAL_SKIP'])"
    done = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": src, "GDAL_SKIP": "PDF netCDF"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert {"PDF", "netCDF", "OGR_VRT", "GDALG"} <= set(done.stdout.strip().split(","))


def _linked(url: str) -> dict[str, bytes]:
    """GeoJSON files GDAL answers with a request to ``url``. It compares names and
    values without case, up to a NUL, and matches ``link`` and ``url`` by prefix."""
    props = {"href": url, "url": url}
    link = {"type": "link", "properties": props}
    plain = json.dumps(_collection())[:-1]
    return {
        "link": _crs(link),
        "prefix": _crs({"type": "LINKED", "properties": props}),
        "url-prefix": _crs({"type": "URL2", "properties": props}),
        "nul-in-value": _crs({"type": "URL2\0x", "properties": props}),
        "upper-keys": _crs({"TYPE": "linkage", "PROPERTIES": props}),
        "nul-in-key": _crs({"type\0x": "linkX", "properties": props}),
        "escaped-key": (plain + ',"\\u0063rs":' + json.dumps(link) + "}").encode(),
        "bom": b"\xef\xbb\xbf" + _crs(link),
        "on-a-geometry": json.dumps({**_POINT, "crs": link}).encode(),
        "topojson": json.dumps(
            {"type": "Topology", "objects": {}, "arcs": [], "crs": link}
        ).encode(),
    }


@pytest.mark.parametrize("name", sorted(_linked("")))
def test_a_geojson_that_names_an_address_is_refused_and_never_fetched(
    name: str, client: TestClient, tmp_path: Path, listener: Listener
) -> None:
    url, hits = listener
    data = _linked(url)[name]
    _refused_everywhere(client, tmp_path, "a.geojson", data)
    assert hits() == []
    # The case is live: without the check GDAL makes the request.
    try:
        pyogrio.read_dataframe(_write(tmp_path, "direct.geojson", data))
    except Exception:  # noqa: BLE001 — the 404 may fail the read; the request counts
        pass
    assert hits()


@pytest.mark.parametrize(
    "data",
    [
        b'{"type":"FeatureCollection","crs":{"type":"link","type":"name"}}',
        b'{"CRS":{"type":"link"},"crs":{"type":"name"}}',
        _crs({"type": ["link"]}),
        _crs({"type": 1}),
        b"[1, 2]",
        b"",
        b"{}",
        b'{"type": "FeatureCollection"',
        b"[" * 100_000,
        b'{"a":' * 100_000,
    ],
    ids=[
        "type-twice",
        "crs-twice",
        "type-is-a-list",
        "type-is-a-number",
        "not-an-object",
        "empty",
        "no-layer",
        "cut-short",
        "deep-lists",
        "deep-objects",
    ],
)
def test_a_doubtful_geojson_is_refused(data: bytes, tmp_path: Path) -> None:
    assert content_problem(_write(tmp_path, "a.geojson", data))


@pytest.mark.parametrize(
    "crs",
    [
        {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3857"}},
        {"type": "EPSG", "properties": {"code": 3857}},
        None,
    ],
    ids=["name", "epsg", "null"],
)
def test_an_ordinary_geojson_is_accepted(
    crs: Any, client: TestClient, tmp_path: Path
) -> None:
    # A ``type`` or an ``href`` elsewhere is the user's own data.
    data = _collection(crs=crs)
    data["features"][0]["properties"] = {"type": "link", "href": "http://x", "n": 1.5}
    posted = client.post(
        "/api/v1/uploads?kind=region_boundary",
        files={"file": ("a.geojson", json.dumps(data).encode())},
    )
    assert posted.status_code == 200, posted.text
    staged, _ = stage_source_file(
        posted.json()["path"],
        uploads_dir=tmp_path / "up",
        staging_dir=tmp_path / "stage",
        max_size_bytes=None,
    )
    assert len(pyogrio.read_dataframe(staged)) == 1


@pytest.mark.parametrize(("suffix", "driver"), [(".gpkg", "GPKG"), (".fgb", None)])
def test_a_real_vector_file_is_accepted(
    suffix: str, driver: str | None, tmp_path: Path
) -> None:
    path = tmp_path / f"a{suffix}"
    frame = gpd.GeoDataFrame({"a": [1]}, geometry=[Point(1, 2)], crs="EPSG:4326")
    frame.to_file(path, driver=driver or "FlatGeobuf")
    assert content_problem(path) is None


# --- population rasters -----------------------------------------------------


def _geotiff(path: Path, driver: str = "GTiff", size: int = 1) -> Path:
    with rasterio.open(
        path,
        "w",
        driver=driver,
        width=size,
        height=size,
        count=1,
        dtype="int32",
        crs="EPSG:4326",
        transform=from_origin(0, size, 1, 1),
    ) as dst:
        dst.write(np.full((size, size), 4242, dtype="int32"), 1)
    return path


def _raster_pointer(source: Any) -> bytes:
    return (
        "<VRTDataset rasterXSize='1' rasterYSize='1'>"
        "<GeoTransform>0,1,0,1,0,-1</GeoTransform>"
        "<VRTRasterBand dataType='Int32' band='1'><SimpleSource>"
        f"<SourceFilename relativeToVRT='0'>{source}</SourceFilename>"
        "<SourceBand>1</SourceBand><SrcRect xOff='0' yOff='0' xSize='1' ySize='1'/>"
        "<DstRect xOff='0' yOff='0' xSize='1' ySize='1'/></SimpleSource>"
        "</VRTRasterBand></VRTDataset>"
    ).encode()


def test_a_raster_that_points_at_another_file_is_refused(
    client: TestClient, tmp_path: Path
) -> None:
    data = _raster_pointer(_geotiff(tmp_path / "private.tif"))
    with rasterio.open(_write(tmp_path, "direct.tif", data)) as src:
        assert src.read(1)[0, 0] == 4242  # what GDAL does without the check
    _refused_everywhere(client, tmp_path, "a.tif", data)


@pytest.mark.parametrize(
    ("domain", "key"), [("OVERVIEWS", "OVERVIEW_FILE"), ("overviews", "overview_file")]
)
@pytest.mark.parametrize("target", ["address", "file"])
def test_a_geotiff_whose_overviews_are_elsewhere_is_refused(
    target: str,
    domain: str,
    key: str,
    client: TestClient,
    tmp_path: Path,
    listener: Listener,
) -> None:
    url, hits = listener
    private = _geotiff(tmp_path / "private.tif")
    path = _geotiff(tmp_path / "direct.tif")
    value = f"/vsicurl/{url}" if target == "address" else str(private)
    with rasterio.open(path, "r+") as dst:
        dst.update_tags(ns=domain, **{key: value})
    _refused_everywhere(client, tmp_path, "a.tif", path.read_bytes())
    assert hits() == []
    # Live: GDAL opens what the tag names, though the first open is a GeoTIFF.
    found: list[int] = []
    with rasterio.open(path, driver="GTiff") as src:
        try:
            found = src.overviews(1)
        except RasterioError:
            pass
    assert hits() or found


def test_a_damaged_geotiff_is_refused(client: TestClient, tmp_path: Path) -> None:
    _refused_everywhere(client, tmp_path, "a.tif", b"II*\x00 and nothing else")


def _apply(source: Path | str, tmp_path: Path) -> Any:
    return validate_static_apply_config(
        make_project_config(
            population=make_population_source(params={"source_path": str(source)})
        ),
        uploads_dir=tmp_path / "up",
        staging_dir=tmp_path / "stage",
    )


@pytest.mark.parametrize("name", ["a.pbf", "a.jpg", "a.json", "a.vrt"])
def test_only_a_geotiff_name_is_a_population_source(name: str, tmp_path: Path) -> None:
    """Another kind of upload is not checked as a raster, so its name must not
    reach the raster reader."""
    (tmp_path / "up").mkdir()
    data = _raster_pointer(_geotiff(tmp_path / "private.tif"))
    with pytest.raises(UnresolvableConfigError) as refused:
        _apply(_write(tmp_path / "up", name, data), tmp_path)
    assert refused.value.context["error_code"] == "population_source_invalid"


@pytest.mark.parametrize("driver", ["GTiff", "COG"])
def test_a_real_geotiff_is_accepted(driver: str, tmp_path: Path) -> None:
    (tmp_path / "up").mkdir()
    # 2048: large enough for a COG to carry overviews of its own.
    source = _geotiff(tmp_path / "up" / "POP.TIF", driver=driver, size=2048)
    staged = _apply(source, tmp_path).canonical_pop_params["source_path"]
    assert Path(staged).is_relative_to(tmp_path / "stage")


# --- every other door -------------------------------------------------------


def test_the_bundled_example_files_are_accepted() -> None:
    checked = [
        path
        for path in example_asset_paths()
        if path.suffix in SINGLE_FILE_VECTOR_EXTENSIONS | RASTER_EXTENSIONS
    ]
    assert {path.suffix for path in checked} >= {".tif", ".geojson"}
    for path in checked:
        assert content_problem(path) is None, path.name


def test_a_report_boundary_must_be_a_vector_file(tmp_path: Path) -> None:
    """A photograph's upload is checked as a photograph only, so its name must
    not reach the report's boundary reader."""
    from types import SimpleNamespace

    from ghsci.workflow.phase_thunks import _sandboxed_reader

    root = tmp_path / "up"
    root.mkdir()
    photo = _write(root, "a.jpg", b"\xff\xd8\xff" + _pointer(tmp_path / "x.csv"))
    paths = SimpleNamespace(
        uploads_dir=root, staging_dir=tmp_path / "stage", uploads_max_size_bytes=None
    )
    with _sandboxed_reader(paths)() as local_path:
        with pytest.raises(UnresolvableConfigError):
            local_path(str(photo), "reporting.boundary_layers.urban.path")
        assert Path(local_path(str(photo), "reporting.images.a.path")).exists()
