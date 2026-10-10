"""Tier 5 — the user's app language, saved to the account (enforced mode)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.settings.deployment import DeploymentConfig, I18nSettings
from tests._support.auth_http import accept_invite
from tests._support.identity import seed_invite

pytestmark = pytest.mark.e2e


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    client = TestClient(build_documentation_app(tmp_path))
    seed_invite(
        client.app.state.auth_runtime.store,  # type: ignore[attr-defined]
        email="member@x.it",
        raw_token="member-token",
    )
    accept_invite(client, "member-token")
    yield client


def _set(client: TestClient, tag: str | None) -> dict[str, object]:
    response = client.patch("/api/v1/auth/me/preferences", json={"ui_language": tag})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body: dict[str, object] = response.json()
    return body


def test_the_language_is_saved_to_the_account(client: TestClient) -> None:
    assert client.get("/api/v1/auth/me").json()["ui_language"] is None
    assert _set(client, "en")["ui_language"] == "en"
    assert client.get("/api/v1/auth/me").json()["ui_language"] == "en"
    # null goes back to following the browser.
    assert _set(client, None)["ui_language"] is None


def test_only_an_offered_language_is_accepted(client: TestClient) -> None:
    # Spanish is a preview: refused until the deployment offers it.
    refused = client.patch("/api/v1/auth/me/preferences", json={"ui_language": "es"})
    assert refused.status_code == 400
    assert "ui_language" in refused.text
    unknown = client.patch("/api/v1/auth/me/preferences", json={"ui_language": "xx"})
    assert unknown.status_code == 400

    client.app.state.deployment = DeploymentConfig(  # type: ignore[attr-defined]
        i18n=I18nSettings(preview_languages=["es"])
    )
    assert _set(client, "es")["ui_language"] == "es"


def test_signed_out_users_have_no_account_to_save_to(tmp_path: Path) -> None:
    anonymous = TestClient(build_documentation_app(tmp_path))
    response = anonymous.patch(
        "/api/v1/auth/me/preferences", json={"ui_language": "en"}
    )
    assert response.status_code == 401
