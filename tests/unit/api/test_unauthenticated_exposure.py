"""Tier 2 — sign-in off is not an open door (plan SEC-1).

With ``auth.mode=disabled`` the admin gate lets every caller through. That is
the legacy single-workspace contract (21_MULTI_USER.md §4.0), and it means
``POST /api/v1/system/reset`` with the confirmation phrase wipes the deployment
for whoever sends it. Two layers stop "whoever" from meaning "anyone":

- the ``Origin`` / ``Sec-Fetch-Site`` check (§4.3) runs in every mode, so a web
  page the local user happens to open cannot drive the API from their browser;
- the API answers only callers on its own machine, unless the operator opts in
  with ``auth.allow_unauthenticated_network_access``.

Built over a storage stub that fails any access: every request here is refused,
or fails validation, before a handler could reach storage. That is what lets
this run without DuckDB, and it is itself part of the claim — a refused reset
must not have started.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import NoReturn, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghsci.api.app import create_app
from ghsci.api.docs_app import documentation_auth_settings
from ghsci.settings.deployment import AuthSettings, DeploymentConfig
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.sqlite.auth_store import AuthStore
from ghsci.storage.sqlite.backend import SqliteControlPlane

pytestmark = pytest.mark.unit

_RESET = "/api/v1/system/reset"
_CONFIRM = {"confirm": "DELETE EVERYTHING"}
_OPT_IN = "GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS"


class _NoStorage:
    """A backend that fails the test the moment anything touches it."""

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(f"a refused request reached storage (.{name})")


def _app(auth: AuthSettings | None, **kwargs: object) -> FastAPI:
    return create_app(
        cast(GlobalBackend, _NoStorage()),
        control_plane=cast(SqliteControlPlane, _NoStorage()),
        auth=auth,
        **kwargs,  # type: ignore[arg-type]
    )


def _client(app: FastAPI, host: str = "127.0.0.1") -> TestClient:
    # raise_server_exceptions=False: a request that wrongly reached the stub
    # must read as a 500 in the assertion, not as an error inside the client.
    return TestClient(app, raise_server_exceptions=False, client=(host, 50000))


# ---- the Origin / Fetch-Metadata check runs with sign-in off --------------


@pytest.mark.parametrize("auth", [None, AuthSettings()], ids=["bare", "disabled"])
def test_a_cross_site_factory_reset_is_refused_with_auth_disabled(
    auth: AuthSettings | None,
) -> None:
    """The drive-by: a page on another site POSTs the phrase to localhost."""

    response = _client(_app(auth)).post(
        _RESET, json=_CONFIRM, headers={"Sec-Fetch-Site": "cross-site"}
    )

    assert response.status_code == 403
    assert response.json()["code"] == "cross_origin_rejected"


def test_a_foreign_origin_is_refused_where_fetch_metadata_is_absent() -> None:
    """Browsers send ``Sec-Fetch-Site`` only to trustworthy origins (HTTPS or
    localhost), so a plain-HTTP LAN address is judged by ``Origin`` alone."""

    response = _client(_app(AuthSettings())).post(
        _RESET, json=_CONFIRM, headers={"Origin": "http://attacker.example"}
    )

    assert response.status_code == 403
    assert response.json()["code"] == "cross_origin_rejected"


def test_a_same_origin_browser_request_still_reaches_the_route() -> None:
    """The guard must not cost the local user the admin page. A wrong phrase
    shows the request got as far as validation without starting anything."""

    response = _client(_app(AuthSettings())).post(
        _RESET,
        json={"confirm": "not the phrase"},
        headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "request_validation_failed"


# ---- with sign-in off, only this machine is served -------------------------


@pytest.mark.parametrize(
    "host",
    ["192.0.2.10", "10.1.2.3", "172.17.0.1", "2001:db8::5", "::ffff:192.0.2.10"],
)
def test_callers_on_other_machines_are_refused_with_auth_disabled(host: str) -> None:
    response = _client(_app(AuthSettings()), host).get("/api/v1/health")

    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "unauthenticated_network_access_refused"
    # The refusal says what to do, by the name the operator has to type.
    assert _OPT_IN in body["detail"]


def test_a_remote_factory_reset_is_refused_before_it_starts() -> None:
    """The finding itself: the phrase, sent from the LAN, with no browser
    headers at all — so the Origin check has nothing to object to."""

    response = _client(_app(AuthSettings()), "192.0.2.10").post(_RESET, json=_CONFIRM)

    assert response.status_code == 403
    assert response.json()["code"] == "unauthenticated_network_access_refused"
    # A guard's own rejection still carries the correlation id: the request
    # context middleware stays outermost of every guard.
    assert len(response.headers["x-request-id"]) == 36


def test_a_bare_app_is_as_closed_as_a_disabled_one() -> None:
    response = _client(_app(None), "192.0.2.10").get("/api/v1/health")

    assert response.status_code == 403


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.1.1", "::1", "::ffff:127.0.0.1"])
def test_callers_on_this_machine_are_served(host: str) -> None:
    assert _client(_app(AuthSettings()), host).get("/api/v1/health").status_code == 200


def test_an_in_process_client_without_an_address_is_not_judged() -> None:
    """Only addresses are judged. A TCP peer always has one; a name arrives only
    from an in-process client (Starlette's ``testclient``) or a Unix socket
    (no peer at all), and neither is the network."""

    client = TestClient(_app(AuthSettings()))
    assert client.get("/api/v1/health").status_code == 200


def test_the_first_refusal_is_logged_with_the_way_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _client(_app(AuthSettings()), "192.0.2.10")
    with caplog.at_level(logging.WARNING, logger="ghsci.api.network_guard"):
        client.get("/api/v1/health")
        client.get("/api/v1/health")

    refusals = [r for r in caplog.records if r.name == "ghsci.api.network_guard"]
    # Once: uvicorn's access log already records every 403 with its address.
    assert len(refusals) == 1
    message = refusals[0].getMessage()
    assert "192.0.2.10" in message
    assert _OPT_IN in message


# ---- the opt-in, and the modes where it does not apply ---------------------


def test_the_opt_in_serves_the_network_and_keeps_the_origin_check(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="ghsci.api"):
        app = _app(AuthSettings(allow_unauthenticated_network_access=True))
    client = _client(app, "192.0.2.10")

    assert client.get("/api/v1/health").status_code == 200
    cross_site = client.post(
        _RESET, json=_CONFIRM, headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert cross_site.status_code == 403
    assert cross_site.json()["code"] == "cross_origin_rejected"
    # Opting in is said out loud at startup, every startup.
    assert any(
        "allow_unauthenticated_network_access" in r.getMessage() for r in caplog.records
    )


def test_signed_in_modes_leave_remote_callers_to_their_session_gates(
    tmp_path: Path,
) -> None:
    """The beta runs ``enforced`` and its administrators work remotely through
    nginx. Nothing here may touch them: a remote caller meets the session
    gate's 401, never this guard's 403."""

    store = AuthStore(tmp_path / "auth.sqlite")
    try:
        app = _app(
            documentation_auth_settings(tmp_path / ".auth-enforced"),
            auth_store=store,
        )
        client = _client(app, "192.0.2.10")

        assert client.get("/api/v1/health").status_code == 200
        assert client.post(_RESET, json=_CONFIRM).status_code == 401
    finally:
        store.close()


def test_the_opt_in_is_off_by_default_and_named_as_documented(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert AuthSettings().allow_unauthenticated_network_access is False

    monkeypatch.setenv(_OPT_IN, "true")
    assert DeploymentConfig().auth.allow_unauthenticated_network_access is True
