"""Tier 5 — the admin access-request queue (§4.5).

Conversion is the interesting part: it turns a request into an invite in one
`auth.sqlite` transaction, so there is no state where the invite exists and the
request still reads as pending — which would show the address twice and invite
a second invite.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.bootstrap import main as bootstrap_main
from ghsci.auth.mail import DeliveryReport
from tests._support.auth_http import accept_invite, enroll_and_verify_totp

_PUBLIC = "/api/v1/auth/access-requests"
_QUEUE = "/api/v1/admin/access-requests"


@pytest.fixture
def admin_client(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    """A signed-in administrator with recent MFA, over the hermetic app.

    Built the way ``test_auth_flow`` builds one: the real bootstrap CLI against
    the same store the app opens, then the real accept + TOTP flow.
    """

    monkeypatch.setenv("GHSCI_STORAGE__DATA_DIR", str(tmp_path))
    client = TestClient(build_documentation_app(tmp_path))
    assert bootstrap_main(["--email", "admin@example.org"]) == 0
    match = re.search(r"#token=([A-Za-z0-9_\-]+)", capsys.readouterr().out)
    assert match
    accept_invite(client, match.group(1))
    enroll_and_verify_totp(client)
    yield client


@pytest.mark.e2e
def test_the_queue_lists_pending_requests_oldest_first(
    admin_client: TestClient,
) -> None:
    for name in ("ada", "grace", "alan"):
        admin_client.post(_PUBLIC, json={"email": f"{name}@example.org"})

    page = admin_client.get(_QUEUE, params={"status": "pending"}).json()

    assert [item["email"] for item in page["items"]] == [
        "ada@example.org",
        "grace@example.org",
        "alan@example.org",
    ]
    assert page["next_cursor"] is None


@pytest.mark.e2e
def test_public_queue_capacity_is_enforced_without_an_oracle(
    admin_client: TestClient,
) -> None:
    state = admin_client.app.state  # type: ignore[attr-defined]
    state.auth_runtime = replace(
        state.auth_runtime,
        settings=state.auth_runtime.settings.model_copy(
            update={"access_request_max_pending": 1}
        ),
    )

    first = admin_client.post(_PUBLIC, json={"email": "first@example.org"})
    dropped = admin_client.post(_PUBLIC, json={"email": "second@example.org"})

    # Capacity is private: stored and dropped submissions are indistinguishable.
    assert first.status_code == dropped.status_code == 202
    assert first.json() == dropped.json() == {"status": "accepted"}
    items = admin_client.get(_QUEUE, params={"status": "pending"}).json()["items"]
    assert [item["email"] for item in items] == ["first@example.org"]


@pytest.mark.e2e
def test_converting_a_request_creates_an_invite_and_closes_it(
    admin_client: TestClient,
) -> None:
    admin_client.post(_PUBLIC, json={"email": "ada@example.org", "note": "hello"})
    request_id = admin_client.get(_QUEUE).json()["items"][0]["id"]

    created = admin_client.post(f"{_QUEUE}/{request_id}/invite")

    assert created.status_code == 201
    body = created.json()
    # Manual delivery until the mail seam ships — declared, so the UI is not
    # built against a field that does not exist yet.
    assert body["delivery"] == "manual"
    # Same shape as the direct-invite route: relative unless a public base URL
    # is configured, and the token rides in the FRAGMENT so it never reaches a
    # server log or a Referer header.
    assert "#token=" in body["invite_url"]
    assert "?token=" not in body["invite_url"]
    # The request is closed and linked in the SAME transaction as the invite.
    row = admin_client.get(f"{_QUEUE}?status=invited").json()["items"][0]
    assert row["id"] == request_id
    assert row["status"] == "invited"
    assert row["invite_id"] == body["invite_id"]
    assert row["handled_at"] is not None


@pytest.mark.e2e
def test_a_second_administrator_loses_rather_than_double_inviting(
    admin_client: TestClient,
) -> None:
    admin_client.post(_PUBLIC, json={"email": "ada@example.org"})
    request_id = admin_client.get(_QUEUE).json()["items"][0]["id"]

    assert admin_client.post(f"{_QUEUE}/{request_id}/invite").status_code == 201
    second = admin_client.post(f"{_QUEUE}/{request_id}/invite")

    assert second.status_code == 409
    assert second.json()["code"] == "access_request_not_pending"


@pytest.mark.e2e
def test_dismissing_keeps_the_decision(admin_client: TestClient) -> None:
    """PATCH, not DELETE: the dismissal is what an administrator looks at when
    the person emails to ask what happened."""

    admin_client.post(_PUBLIC, json={"email": "ada@example.org"})
    request_id = admin_client.get(_QUEUE).json()["items"][0]["id"]

    updated = admin_client.patch(f"{_QUEUE}/{request_id}", json={"status": "dismissed"})

    assert updated.status_code == 200
    assert updated.json()["status"] == "dismissed"
    assert admin_client.get(f"{_QUEUE}?status=pending").json()["items"] == []
    # ...and the address may ask again, because the pending index released it.
    assert admin_client.post(
        _PUBLIC, json={"email": "ada@example.org"}
    ).status_code == (202)
    assert len(admin_client.get(f"{_QUEUE}?status=pending").json()["items"]) == 1


@pytest.mark.e2e
def test_the_queue_is_admin_only(tmp_path: Path) -> None:
    anonymous = TestClient(build_documentation_app(tmp_path))

    assert anonymous.get(_QUEUE).status_code == 401
    assert anonymous.patch(f"{_QUEUE}/x", json={"status": "dismissed"}).status_code == (
        401
    )


@pytest.mark.e2e
def test_a_failed_delivery_still_leaves_a_usable_invite(
    admin_client: TestClient,
) -> None:
    """The invite has already committed when delivery runs.

    Reporting an error would read as "that failed, try again" and produce a
    second invite for the same address — so the response is 201 either way, and
    the URL is always returned for the administrator to pass on.
    """

    class _Failing:
        def deliver(self, invitation: object) -> DeliveryReport:
            return DeliveryReport("relay_failed", "connect_failed")

    # `AuthRuntime` is frozen, which is the point — the wiring is built once at
    # startup and nothing reassigns a credential path at runtime. Swap the whole
    # runtime instead.
    state = admin_client.app.state  # type: ignore[attr-defined]
    state.auth_runtime = replace(state.auth_runtime, invitations=_Failing())
    admin_client.post(_PUBLIC, json={"email": "ada@example.org"})
    request_id = admin_client.get(_QUEUE).json()["items"][0]["id"]

    created = admin_client.post(f"{_QUEUE}/{request_id}/invite")

    assert created.status_code == 201
    body = created.json()
    assert body["delivery"] == "relay_failed"
    assert "#token=" in body["invite_url"]
    # ...and the request is still closed: the invite exists.
    assert admin_client.get(f"{_QUEUE}?status=invited").json()["items"][0]["id"] == (
        request_id
    )
