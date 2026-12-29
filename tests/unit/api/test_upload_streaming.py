"""Tier 2 — an upload is refused as its bytes arrive, never after they land
(plan SEC-5).

FastAPI's ``UploadFile`` parameter has Starlette parse the whole form before the
route runs, spooling the file into ``/tmp`` on the root disk; the route's
"mid-stream" size check then counted bytes already stored. These tests drive the
route through raw ASGI, so they see exactly how many body bytes the server read
before it answered, and what it left on disk.
"""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi import FastAPI
from pyproj import CRS
from rasterio.io import MemoryFile
from rasterio.transform import Affine, from_origin

from ghsci.api.auth_errors import RateLimitedProblem
from ghsci.api.errors import ProblemError, problem_error_handler
from ghsci.api.routes import uploads
from ghsci.settings import DeploymentConfig

pytestmark = pytest.mark.unit

_BOUNDARY = "----ghsci-test-boundary"
_MIB = 2**20
_JPEG = b"\xff\xd8\xff\xe0" + b"j" * 64


def _app(tmp_path: Path, **storage: Any) -> FastAPI:
    """The route on a bare app. No reserve unless a test sets one, so the
    host's free space never decides a test."""
    storage.setdefault("uploads_reserve_bytes", 0)
    app = FastAPI()
    app.include_router(uploads.router)
    app.add_exception_handler(ProblemError, problem_error_handler)
    app.state.deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
                **storage,
            }
        }
    )
    return app


def _head(filename: str, name: str = "file") -> bytes:
    return (
        f"--{_BOUNDARY}\r\n"
        f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()


_TAIL = f"\r\n--{_BOUNDARY}--\r\n".encode()


def _form(filename: str, content: bytes) -> bytes:
    return _head(filename) + content + _TAIL


def _object(size: int) -> bytes:
    """A GeoJSON's worth of ``size`` bytes: the kept files' content is checked."""
    head, tail = b'{"type":"FeatureCollection","features":[', b"]}"
    return head + b" " * (size - len(head) - len(tail)) + tail


def _zeros(total: int, chunk: int = 64 * 1024) -> Iterator[bytes]:
    """``total`` bytes, made as they are asked for: a 1 GiB body costs nothing
    unless the server reads it."""
    sent = 0
    while sent < total:
        size = min(chunk, total - sent)
        sent += size
        yield bytes(size)


class _Sent:
    status: int
    headers: dict[str, str]
    body: bytes
    read: int  # body bytes the server pulled off the stream

    def json(self) -> Any:
        return json.loads(self.body)


def _post(
    app: FastAPI,
    kind: str,
    chunks: Iterable[bytes],
    *,
    declared: int | None = None,
    content_type: str = f"multipart/form-data; boundary={_BOUNDARY}",
    disconnect_after: int | None = None,
) -> _Sent:
    """One POST /api/v1/uploads over raw ASGI, the body fed chunk by chunk."""
    result = _Sent()
    result.read, result.body = 0, b""
    stream = iter(chunks)
    pending: bytes | None = next(stream, None)

    async def receive() -> dict[str, Any]:
        nonlocal pending
        if disconnect_after is not None and result.read >= disconnect_after:
            return {"type": "http.disconnect"}
        if pending is None:
            return {"type": "http.request", "body": b"", "more_body": False}
        chunk, pending = pending, next(stream, None)
        result.read += len(chunk)
        return {"type": "http.request", "body": chunk, "more_body": pending is not None}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            result.status = message["status"]
            result.headers = {k.decode(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            result.body += message.get("body", b"")

    headers = [(b"content-type", content_type.encode())]
    if declared is not None:
        headers.append((b"content-length", str(declared).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/uploads",
        "raw_path": b"/api/v1/uploads",
        "root_path": "",
        "query_string": f"kind={kind}".encode(),
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    asyncio.run(app(scope, receive, send))  # type: ignore[arg-type]
    return result


def _stored(tmp_path: Path) -> list[Path]:
    root = tmp_path / "uploads"
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


# --- the plan's "done when" ---------------------------------------------


def test_a_1_gib_post_to_a_10_mib_profile_is_refused_within_its_first_megabyte(
    tmp_path: Path,
) -> None:
    body = [_head("hero.jpg"), _JPEG, *_zeros(2**30), _TAIL]
    declared = sum(len(c) for c in body[:2]) + 2**30 + len(_TAIL)
    sent = _post(_app(tmp_path), "report_image", body, declared=declared)
    assert sent.status == 413
    assert sent.json()["code"] == "payload_too_large"
    assert sent.read <= _MIB
    assert _stored(tmp_path) == []


def test_without_a_declared_length_it_stops_at_the_profile_limit(
    tmp_path: Path,
) -> None:
    """Chunked: nothing says how long the body is, so the server reads up to the
    profile's 10 MiB, and not a megabyte past it."""
    body = [_head("hero.jpg"), _JPEG, *_zeros(2**30), _TAIL]
    sent = _post(_app(tmp_path), "report_image", body)
    assert sent.status == 413
    assert sent.json()["code"] == "payload_too_large"
    assert 10 * _MIB < sent.read <= 11 * _MIB
    assert _stored(tmp_path) == []


def test_the_file_is_written_where_it_is_kept_and_nowhere_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No spooled form: Starlette's parser, which writes to /tmp, never runs."""
    from starlette.formparsers import MultiPartParser

    def spooling(*_: Any, **__: Any) -> Any:
        raise AssertionError("the upload went through Starlette's spooled form")

    monkeypatch.setattr(MultiPartParser, "parse", spooling)
    content = b'{"type":"FeatureCollection","features":[]}' + b" " * (3 * _MIB)
    sent = _post(_app(tmp_path), "region_boundary", [_form("b.geojson", content)])
    assert sent.status == 200, sent.body
    stored = Path(sent.json()["path"])
    assert stored.read_bytes() == content
    assert sent.json()["size_bytes"] == len(content)
    assert _stored(tmp_path) == [stored]


# --- what a file must be ---------------------------------------------------


def test_a_signature_split_across_chunks_is_still_read(tmp_path: Path) -> None:
    form = _form("hero.jpg", _JPEG)
    sent = _post(
        _app(tmp_path), "report_image", [form[i : i + 1] for i in range(len(form))]
    )
    assert sent.status == 200, sent.body
    assert Path(sent.json()["path"]).read_bytes() == _JPEG


@pytest.mark.parametrize("content", [b"<svg onload=alert(1)>", b"\xff\xd8", b""])
def test_content_that_is_not_the_profiles_is_refused_and_not_kept(
    tmp_path: Path, content: bytes
) -> None:
    sent = _post(_app(tmp_path), "report_image", [_form("hero.jpg", content)])
    assert sent.status == 400
    assert sent.json()["code"] == "upload_rejected"
    assert _stored(tmp_path) == []


@pytest.mark.parametrize(
    ("crs", "pixel", "fits"),
    [
        pytest.param("ESRI:54009", 100.0, True, id="mollweide-100m"),
        pytest.param(CRS.from_user_input("ESRI:54009").to_wkt(), 100.0, True, id="wkt"),
        pytest.param("ESRI:54009", 1000.0, False, id="mollweide-1km"),
        pytest.param("EPSG:32628", 100.0, False, id="utm"),
        pytest.param("ESRI:54009", Affine(100, 5, 0, 5, -100, 0), False, id="sheared"),
        pytest.param("ESRI:54009", Affine(100, 0, 0, 0, 100, 0), False, id="south-up"),
    ],
)
def test_a_population_upload_says_whether_it_fits_the_worldwide_grids(
    tmp_path: Path, crs: str, pixel: float | Affine, fits: bool
) -> None:
    with MemoryFile() as memory:
        with memory.open(
            driver="GTiff",
            width=2,
            height=2,
            count=1,
            dtype="float32",
            crs=crs,
            transform=pixel
            if isinstance(pixel, Affine)
            else from_origin(0, 0, pixel, pixel),
        ) as raster:
            raster.write(np.ones((1, 2, 2), dtype="float32"))
        content = memory.read()
    sent = _post(_app(tmp_path), "population_raster", [_form("pop.tif", content)])
    assert sent.status == 200, sent.body
    assert sent.json()["fits_worldwide_grid"] is fits


def test_no_other_upload_is_asked_whether_it_fits(tmp_path: Path) -> None:
    sent = _post(_app(tmp_path), "report_image", [_form("hero.jpg", _JPEG)])
    assert sent.json()["fits_worldwide_grid"] is None


def _zip(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return out.getvalue()


def test_a_zip_upload_gets_the_gtfs_archive_checks(tmp_path: Path) -> None:
    feed = _zip({"stops.txt": b"stop_id,stop_lat,stop_lon\n1,28.1,-15.4\n"})
    ok = _post(_app(tmp_path), "gtfs_zip", [_form("feed.zip", feed)])
    assert ok.status == 200, ok.body

    bomb = _zip({"stop_times.txt": bytes(64 * _MIB)})  # expands ~1000 times
    refused = _post(_app(tmp_path), "gtfs_zip", [_form("bomb.zip", bomb)])
    assert refused.status == 400
    assert refused.json()["code"] == "upload_rejected"
    assert "expands" in refused.json()["detail"]

    fake = _post(
        _app(tmp_path), "gtfs_zip", [_form("fake.zip", b"PK\x03\x04zip-bytes")]
    )
    assert fake.status == 400
    assert fake.json()["code"] == "upload_rejected"
    assert _stored(tmp_path) == [Path(ok.json()["path"])]


# --- what an upload may be -------------------------------------------------


@pytest.mark.parametrize(
    ("form", "content_type"),
    [
        (_head("a.geojson") + b"{}\r\n" + _form("b.geojson", b"{}"), None),
        (
            f'--{_BOUNDARY}\r\nContent-Disposition: form-data; name="x"\r\n\r\n'
            f"1\r\n--{_BOUNDARY}--\r\n".encode(),
            None,
        ),  # no file
        (b'{"file": "x"}', "application/json"),
    ],
    ids=["two files", "no file", "not multipart"],
)
def test_an_upload_is_one_file_in_a_multipart_form(
    tmp_path: Path, form: bytes, content_type: str | None
) -> None:
    app = _app(tmp_path)
    sent = (
        _post(app, "region_boundary", [form])
        if content_type is None
        else _post(app, "region_boundary", [form], content_type=content_type)
    )
    assert sent.status == 400, sent.body
    assert sent.json()["code"] == "upload_rejected"
    assert _stored(tmp_path) == []


def test_a_client_that_goes_away_leaves_no_partial_file(tmp_path: Path) -> None:
    body = [_head("b.geojson"), *_zeros(4 * _MIB), _TAIL]
    sent = _post(_app(tmp_path), "region_boundary", body, disconnect_after=_MIB)
    assert sent.status == 400  # answered, not raised as a server error
    assert _stored(tmp_path) == []
    assert sent.read <= 2 * _MIB


# --- quotas, free space, rate -----------------------------------------------


def test_an_account_s_uploads_stop_at_its_quota(tmp_path: Path) -> None:
    app = _app(tmp_path, uploads_quota_bytes=6 * _MIB)
    first = _post(app, "region_boundary", [_form("a.geojson", _object(4 * _MIB))])
    assert first.status == 200, first.body

    # Declared: refused before its body is read.
    body = [_head("b.geojson"), *_zeros(4 * _MIB), _TAIL]
    declared = sum(len(c) for c in body)
    early = _post(app, "region_boundary", body, declared=declared)
    assert early.status == 413
    problem = early.json()
    assert problem["code"] == "upload_quota_exceeded"
    assert problem["context"] == {"quota_bytes": 6 * _MIB, "used_bytes": 4 * _MIB}
    assert early.read <= _MIB

    # Undeclared: stopped at the quota, mid-stream.
    late = _post(app, "region_boundary", body)
    assert late.status == 413
    assert late.json()["code"] == "upload_quota_exceeded"
    assert late.read <= 3 * _MIB
    assert len(_stored(tmp_path)) == 1

    small = _post(app, "region_boundary", [_form("c.geojson", _object(_MIB))])
    assert small.status == 200, small.body


def test_the_quota_counts_what_the_usage_page_shows(tmp_path: Path) -> None:
    """One measure for the quota enforced and the usage displayed: symlinks
    count for nothing in either."""
    from ghsci.api.maintenance_service import dir_size

    app = _app(tmp_path, uploads_quota_bytes=6 * _MIB)
    first = _post(app, "region_boundary", [_form("a.geojson", _object(4 * _MIB))])
    assert first.status == 200, first.body
    outside = tmp_path / "outside.bin"
    outside.write_bytes(bytes(_MIB))
    (tmp_path / "uploads" / "link").symlink_to(outside)

    body = [_head("b.geojson"), *_zeros(4 * _MIB), _TAIL]
    refused = _post(app, "region_boundary", body, declared=sum(len(c) for c in body))

    assert refused.status == 413
    used = refused.json()["context"]["used_bytes"]
    assert used == dir_size(tmp_path / "uploads") == 4 * _MIB


def test_an_upload_never_takes_the_volume_s_last_free_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reserve = 100 * _MIB
    monkeypatch.setattr(uploads, "_free_bytes", lambda _path: reserve + 2 * _MIB)
    app = _app(tmp_path, uploads_reserve_bytes=reserve)
    fits = _post(app, "region_boundary", [_form("a.geojson", _object(_MIB))])
    assert fits.status == 200, fits.body

    body = [_head("b.geojson"), *_zeros(3 * _MIB), _TAIL]
    full = _post(app, "region_boundary", body)
    assert full.status == 507
    assert full.json()["code"] == "upload_storage_full"
    assert full.read <= 3 * _MIB
    assert len(_stored(tmp_path)) == 1


def test_uploads_are_rate_limited_per_account(tmp_path: Path) -> None:
    app = _app(tmp_path, uploads_per_hour=2)
    for name in ("a.geojson", "b.geojson"):
        assert _post(app, "region_boundary", [_form(name, _object(99))]).status == 200
    third = _post(app, "region_boundary", [_form("c.geojson", b"{}")])
    assert third.status == 429
    assert third.json()["code"] == RateLimitedProblem.problem_code
    assert int(third.headers["retry-after"]) > 0
    assert len(_stored(tmp_path)) == 2
