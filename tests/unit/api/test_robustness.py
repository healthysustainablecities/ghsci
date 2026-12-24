"""Adversarial regressions for bounded uploads and API lifecycle failures."""

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock

import anyio
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghsci.api import app as factories
from ghsci.api import create_app
from ghsci.api.docs_app import build_documentation_app
from ghsci.api.lifespan import build_lifespan, close_resource
from ghsci.api.routes import uploads
from ghsci.settings import DeploymentConfig
from tests._support.workflow_plane import make_control_plane
from tests.unit.api.test_upload_streaming import (
    _BOUNDARY,
    _JPEG,
    _MIB,
    _TAIL,
    _app,
    _form,
    _head,
    _post,
    _stored,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "part", ["header", "headers", "parts", "truncated", "boundary"]
)
def test_multipart_metadata_is_bounded_and_partial_files_are_removed(
    tmp_path: Path, part: str
) -> None:
    content_type = f"multipart/form-data; boundary={_BOUNDARY}"
    if part == "header":
        chunks = [_head("hero.jpg"), _JPEG, f"\r\n--{_BOUNDARY}\r\nX: ".encode()]
        chunks += [b"x" * 1024] * 100
    elif part == "parts":
        chunks = [
            f'--{_BOUNDARY}\r\nContent-Disposition: form-data; name="x"\r\n\r\n\r\n'.encode()
        ] * 100
    elif part == "boundary":
        content_type = "multipart/form-data; boundary=" + "x" * 201
        chunks = [b"unused"]
    elif part == "headers":
        chunks = [f"--{_BOUNDARY}\r\n".encode(), *([b"X: y\r\n"] * 40)]
    else:
        chunks = [_head("hero.jpg"), _JPEG]
    response = _post(_app(tmp_path), "report_image", chunks, content_type=content_type)
    assert response.status == 400
    assert _stored(tmp_path) == []
    if part == "header":
        assert response.read < 20 * 1024


def test_overlapping_uploads_cannot_spend_the_same_quota(tmp_path: Path) -> None:
    async def run() -> None:
        app = _app(tmp_path, uploads_quota_bytes=6 * _MIB)
        started, finish = anyio.Event(), anyio.Event()
        content = _JPEG + b"x" * (4 * _MIB - len(_JPEG))

        async def slow_body():
            yield _head("first.jpg")
            yield content
            started.set()
            await finish.wait()
            yield _TAIL

        results = []
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:

            async def send(body) -> None:
                results.append(
                    await client.post(
                        "/api/v1/uploads?kind=report_image",
                        content=body,
                        headers={
                            "Content-Type": f"multipart/form-data; boundary={_BOUNDARY}"
                        },
                    )
                )

            async with anyio.create_task_group() as tasks:
                tasks.start_soon(send, slow_body())
                await started.wait()
                tasks.start_soon(send, _form("second.jpg", content))
                with anyio.fail_after(5):
                    while not any(
                        users == 2
                        for _, users in app.state.upload_admission.owners.values()
                    ):
                        await anyio.sleep(0)
                finish.set()
        assert sorted(r.status_code for r in results) == [200, 413]
        assert sum(p.stat().st_size for p in _stored(tmp_path)) == 4 * _MIB
        assert app.state.upload_admission.owners == {}

    anyio.run(run)


def test_waiting_owner_cancellation_releases_its_registration(tmp_path: Path) -> None:
    async def run() -> None:
        admission = uploads._UploadAdmission()

        async def waiter() -> None:
            with anyio.move_on_after(0.01):
                async with admission.owner(tmp_path):
                    pytest.fail("a second upload entered the same owner's slot")

        async with admission.owner(tmp_path):
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(waiter)
            assert admission.owners[tmp_path][1] == 1
        assert admission.owners == {}
        async with admission.owner(tmp_path):
            pass

    anyio.run(run)


def test_different_owners_cannot_spend_the_same_disk_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.api.errors import UploadStorageFullError

    monkeypatch.setattr(
        uploads,
        "_free_bytes",
        lambda _: (
            3 * _MIB - sum(p.stat().st_size for p in tmp_path.rglob("*") if p.is_file())
        ),
    )
    disk, ready = threading.Lock(), threading.Barrier(2)

    def write(owner: str) -> bool:
        root = tmp_path / owner
        root.mkdir()
        dest = uploads._Destination(
            root, uploads.UPLOAD_PROFILES["report_image"], [], disk, 0
        )
        dest.open("hero.jpg")
        ready.wait(timeout=5)
        try:
            dest.write(_JPEG + b"x" * (2 * _MIB - len(_JPEG)))
            dest.close()
            return True
        except UploadStorageFullError:
            dest.discard()
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(write, ["a", "b"])) == [False, True]
    assert sum(p.stat().st_size for p in tmp_path.rglob("*") if p.is_file()) == 2 * _MIB


@pytest.mark.parametrize("route", ["validate", "annotate"])
def test_invalid_config_encoding_is_a_client_error(tmp_path: Path, route: str) -> None:
    backend = build_documentation_app(tmp_path).state.backend
    client = TestClient(create_app(backend, control_plane=make_control_plane(tmp_path)))
    response = client.post(
        f"/api/v1/config/{route}",
        content=b"\xff",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.headers["content-type"] == "application/problem+json"


@pytest.mark.parametrize("failure", ["app", "lineage", "workflow", "success"])
def test_failed_factory_releases_acquired_stores(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str
) -> None:
    backend, manager, tiles, supervisor = Mock(), Mock(), Mock(), Mock()
    manager.open_global_backend.return_value = backend
    app = FastAPI()
    app.state.worker_supervisor = supervisor
    monkeypatch.setattr(factories, "StorageManager", lambda **_: manager)
    monkeypatch.setattr(factories, "open_map_tile_cache", lambda _: tiles)
    monkeypatch.setattr(factories, "validate_deployment", lambda _: None)

    def fail(*args, **kwargs):
        raise RuntimeError(failure)

    monkeypatch.setattr(
        factories, "create_app", fail if failure == "app" else lambda *a, **kw: app
    )
    monkeypatch.setattr(
        factories,
        "build_lineage_emitter",
        fail if failure == "lineage" else lambda *a, **kw: None,
    )
    monkeypatch.setattr(
        factories,
        "install_workflow",
        fail if failure == "workflow" else lambda **kw: None,
    )
    config = DeploymentConfig.model_validate({"storage": {"data_dir": str(tmp_path)}})
    if failure == "success":
        monkeypatch.setattr(factories, "install_workflow", lambda *a, **kw: None)
        result = factories.create_app_from_deployment(config)
        backend.close.assert_not_called()
        result.state.resources.close()
        result.state.resources.close()
    else:
        with pytest.raises(RuntimeError, match=failure):
            factories.create_app_from_deployment(config)
    backend.close.assert_called_once()
    manager.close_auth_store.assert_called_once()
    if failure != "app":
        tiles.close.assert_called_once()
    if failure in ("workflow", "success"):
        manager.close_control_plane.assert_called_once()
        supervisor.shutdown.assert_called_once()


def test_failed_startup_still_attempts_every_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ghsci.api import lifespan

    called = []
    resources = ExitStack()
    resources.callback(close_resource, "last", lambda: called.append("last"))

    def broken_close():
        called.append("broken")
        raise RuntimeError("close failed")

    resources.callback(close_resource, "broken", broken_close)
    app = FastAPI()
    app.state.resources = resources

    async def fail(*args, **kwargs):
        raise ValueError("startup failed")

    monkeypatch.setattr(lifespan, "_converge_at_startup", fail)
    context = build_lifespan(
        deployment=DeploymentConfig(), backend=Mock(), auth_store=None
    )

    async def run():
        with pytest.raises(ValueError, match="startup failed"):
            async with context(app):
                pytest.fail("startup should fail before serving")

    anyio.run(run)
    assert called == ["broken", "last"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/workflow-runs/not-a-uuid"),
        ("POST", "/api/v1/workflow-runs/not-a-uuid/cancel"),
    ],
)
def test_a_malformed_workflow_run_id_is_a_client_error(
    tmp_path: Path, method: str, path: str
) -> None:
    """As a ``str`` the id reached the control plane's UUID parse, a 500."""
    backend = build_documentation_app(tmp_path).state.backend
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    response = TestClient(app, raise_server_exceptions=False).request(method, path)
    assert response.status_code == 400
    assert response.json()["code"] == "request_validation_failed"
