"""HTTP-level isolation, disclosure, and early-response regressions."""

import asyncio
import base64
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import unquote

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghsci.api import auth_dependencies as auth
from ghsci.api import create_app
from ghsci.api.db_gate import DbExecutionGate
from ghsci.api.downloads import file_response
from ghsci.api.maintenance_service import clear_downloads
from ghsci.api.middleware.observability import RequestContextMiddleware
from ghsci.api.pagination import InvalidCursorError, decode_cursor
from ghsci.principal import acting_as, current_principal
from ghsci.settings import DeploymentConfig

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_http_identity_reaches_routes_and_storage_without_crossing_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    gate = DbExecutionGate(
        max_pending=16, admission_timeout_s=2, max_concurrent_execution=4
    )
    loop_thread = threading.get_ident()

    @contextmanager
    def repository():
        yield None

    runtime = SimpleNamespace(
        settings=SimpleNamespace(mode="enforced"),
        store=SimpleNamespace(repository=repository),
        totp=SimpleNamespace(is_confirmed=lambda *args: True),
    )
    app.state.auth_runtime = runtime

    def resolve(request, runtime, *args):
        assert threading.get_ident() != loop_thread
        caller = SimpleNamespace(
            user=SimpleNamespace(id=request.headers["x-user"], role="admin"),
            session=SimpleNamespace(state="active"),
        )
        auth._bind(request, caller)
        return caller

    monkeypatch.setattr(auth, "_resolve_identity", resolve)
    monkeypatch.setattr(auth, "_resolve_token", resolve)

    @app.get("/async")
    async def asynchronous(identity: auth.SessionDep):
        await asyncio.sleep(0)
        return [current_principal(), await gate.run(current_principal)]

    @app.get("/sync")
    def synchronous(identity: auth.CurrentUserDep):
        return current_principal()

    @app.get("/admin")
    async def administrator(identity: auth.AdminDep):
        return await gate.run(current_principal)

    @app.get("/public")
    async def public():
        return current_principal()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for headers in ({}, {"Authorization": "Bearer token"}):
            responses = await asyncio.gather(
                *[
                    client.get("/async", headers={"x-user": user, **headers})
                    for user in ("alice", "bob")
                ]
            )
            assert [r.json() for r in responses] == [["alice", "alice"], ["bob", "bob"]]
        assert (
            await client.get("/sync", headers={"x-user": "carol"})
        ).json() == "carol"
        assert (
            await client.get("/admin", headers={"x-user": "admin"})
        ).json() == "admin"
        with acting_as("must-not-be-inherited"):
            assert (await client.get("/public")).json() is None
    assert current_principal() is None


def test_validation_does_not_echo_private_configuration_values() -> None:
    app = create_app(Mock(), reconcile_at_startup=False)
    response = TestClient(app).post(
        "/api/v1/config/validate", json={"private_key": "never-echo-this-value"}
    )
    assert response.status_code == 400
    assert "never-echo-this-value" not in response.text
    assert response.json()["context"]["errors"]


@pytest.mark.parametrize("route", ["validate", "annotate"])
@pytest.mark.parametrize("payload", [b"1" * 5000, b"[" * 10000 + b"]" * 10000])
def test_json_parser_limits_are_client_errors(route: str, payload: bytes) -> None:
    client = TestClient(create_app(Mock(), reconcile_at_startup=False))
    response = client.post(
        f"/api/v1/config/{route}",
        content=payload,
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400
    # The annotate body is a typed parameter: FastAPI answers its parse failures.
    assert response.json()["code"] == (
        "request_validation_failed" if route == "validate" else "http_400"
    )


def test_a_cursor_over_the_json_depth_limit_is_refused() -> None:
    payload = b"[" * 10000 + b"]" * 10000
    token = "v1." + base64.urlsafe_b64encode(payload).decode()
    with pytest.raises(InvalidCursorError):
        decode_cursor(token)


@pytest.mark.parametrize("failure", ["origin", "size", "not_found", "exception"])
def test_security_policy_covers_early_and_unexpected_errors(
    failure: str, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(Mock(), reconcile_at_startup=False, max_body_bytes=64)

    @app.get("/crash")
    def crash():
        raise RuntimeError("private-implementation-detail")

    client = TestClient(app, raise_server_exceptions=False)
    if failure == "origin":
        response = client.post(
            "/api/v1/config/validate", headers={"Sec-Fetch-Site": "cross-site"}
        )
        expected = 403
    elif failure == "size":
        response = client.post("/api/v1/config/validate", content=b"x" * 65)
        expected = 413
    else:
        response = client.get("/crash" if failure == "exception" else "/api/v1/missing")
        expected = 500 if failure == "exception" else 404
    assert response.status_code == expected
    csp = response.headers["content-security-policy"]
    assert (
        csp == "frame-ancestors 'none'"
        if failure == "exception"
        else csp.startswith("default-src 'none'")
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["traceparent"]
    assert response.headers["x-request-id"]
    if "request_id" in response.json():
        assert response.headers["x-request-id"] == response.json()["request_id"]
    assert "private-implementation-detail" not in response.text
    if failure == "exception":
        record = next(r for r in caplog.records if r.name == "ghsci.api")
        assert record.request_id == response.json()["request_id"]
        assert record.trace_id == response.json()["trace_id"]


@pytest.mark.parametrize("path", ["/api/v1/uploads-other", "/api/v1/uploads/profiles"])
def test_upload_prefix_cannot_exempt_other_endpoints(path: str) -> None:
    app = create_app(Mock(), reconcile_at_startup=False, max_body_bytes=64)
    assert TestClient(app).post(path, content=b"x" * 65).status_code == 413


@pytest.mark.parametrize(
    "filename",
    ["ordinary.csv", 'city "quoted".csv', "città.csv", "x\r\nX-Injected: yes"],
)
def test_download_names_are_encoded_without_header_injection(filename: str) -> None:
    response = file_response("content", media_type="text/csv", filename=filename)
    field = response.headers["content-disposition"]
    assert "\r" not in field and "\n" not in field
    if "filename*=" in field:
        assert unquote(field.split("utf-8''", 1)[1]) == filename
    else:
        assert field == f'attachment; filename="{filename}"'


def test_cache_clear_reuses_the_injected_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.storage.sqlite import connection

    config = DeploymentConfig.model_validate({"storage": {"data_dir": str(tmp_path)}})
    root = Path(config.cache.dir)
    root.mkdir(parents=True)
    (root / "old-input").write_bytes(b"data")
    catalog = Mock()
    monkeypatch.setattr(
        connection,
        "open_connection",
        Mock(side_effect=AssertionError("extra connection")),
    )
    clear_downloads(config, catalog=catalog)
    assert list(root.iterdir()) == []
    catalog.forget_payloads_under.assert_called_once_with(str(root.resolve()))
