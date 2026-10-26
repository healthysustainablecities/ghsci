"""Tier 5 — the administration lists page like every other list.

They took ``cursor`` and answered ``next_cursor``, a dialect of their own, and
sent no ``Link`` header. They now take ``page_token`` and answer
``next_page_token`` with ``Link: <…>; rel="next"``; for one release the old
names still work, so a console loaded before the upgrade keeps paging.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.bootstrap import main as bootstrap_main
from ghsci.storage.ids import AuthInviteId, new_row_id
from ghsci.storage.interfaces.identity import AccessRequest
from tests._support.auth_http import accept_invite, enroll_and_verify_totp
from tests._support.paging import next_link, walk_pages

pytestmark = pytest.mark.e2e

_QUEUE = "/api/v1/admin/access-requests"
_INVITES = "/api/v1/admin/invites"
_T0 = datetime(2026, 9, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def admin_client(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    monkeypatch.setenv("GHSCI_STORAGE__DATA_DIR", str(tmp_path))
    client = TestClient(build_documentation_app(tmp_path))
    assert bootstrap_main(["--email", "admin@example.org"]) == 0
    match = re.search(r"#token=([A-Za-z0-9_\-]+)", capsys.readouterr().out)
    assert match
    accept_invite(client, match.group(1))
    enroll_and_verify_totp(client)
    yield client


def _seed_requests(client: TestClient, count: int) -> list[str]:
    """Straight into the store: the public form allows five an hour per address."""
    store = client.app.state.auth_runtime.store  # type: ignore[attr-defined]
    emails = [f"person{n}@example.org" for n in range(count)]
    with store.repository() as repo:
        for n, email in enumerate(emails):
            repo.admit_access_request(
                AccessRequest(
                    id=str(new_row_id()),
                    email=email,
                    email_normalized=email,
                    created_at=_T0 + timedelta(minutes=n),
                ),
                max_pending=500,
            )
    return emails


def _seed_invites(client: TestClient, count: int) -> list[str]:
    store = client.app.state.auth_runtime.store  # type: ignore[attr-defined]
    emails = [f"guest{n}@example.org" for n in range(count)]
    now = datetime.now(UTC)
    with store.repository() as repo:
        for n, email in enumerate(emails):
            repo.create_invite(
                invite_id=AuthInviteId(new_row_id()),
                email_normalized=email,
                token_hash=f"hash-{n}",
                role="member",
                purpose="invite",
                invited_by=None,
                # After the administrator's own invite, so these list first.
                created_at=now + timedelta(minutes=n + 1),
                expires_at=now + timedelta(days=7),
            )
    return emails


def test_the_queue_pages_by_link_header(admin_client: TestClient) -> None:
    emails = _seed_requests(admin_client, 5)

    pages = walk_pages(admin_client, _QUEUE, {"status": "pending", "limit": 2})

    assert [len(page) for page in pages] == [2, 2, 1]
    assert [item["email"] for page in pages for item in page] == emails


def test_the_link_keeps_the_filter(admin_client: TestClient) -> None:
    _seed_requests(admin_client, 3)
    first = admin_client.get(_QUEUE, params={"status": "pending", "limit": 1})
    target = next_link(first)
    assert target is not None
    assert target.startswith(f"{_QUEUE}?")
    assert "status=pending" in target and "limit=1" in target


def test_invites_page_by_link_header(admin_client: TestClient) -> None:
    emails = _seed_invites(admin_client, 5)

    pages = walk_pages(admin_client, _INVITES, {"limit": 2})

    listed = [item["email"] for page in pages for item in page]
    # Newest first; the administrator's own accepted invite is the last row.
    assert listed[:5] == list(reversed(emails))
    assert len(listed) == len(set(listed))


@pytest.mark.parametrize("url", [_QUEUE, _INVITES])
def test_the_old_cursor_still_pages_for_one_release(
    admin_client: TestClient, url: str
) -> None:
    _seed_requests(admin_client, 3)
    _seed_invites(admin_client, 3)
    first = admin_client.get(url, params={"limit": 1}).json()
    # The old field mirrors the new one, so an old console reads the same token.
    assert first["next_cursor"] == first["next_page_token"] is not None

    by_page_token = admin_client.get(
        url, params={"limit": 1, "page_token": first["next_page_token"]}
    ).json()
    by_cursor = admin_client.get(
        url, params={"limit": 1, "cursor": first["next_cursor"]}
    ).json()

    assert by_cursor["items"] == by_page_token["items"]
    assert by_cursor["items"] != first["items"]


@pytest.mark.parametrize("url", [_QUEUE, _INVITES])
def test_a_page_larger_than_the_ceiling_is_refused(
    admin_client: TestClient, url: str
) -> None:
    response = admin_client.get(url, params={"limit": 201})
    assert response.status_code == 400
    assert response.json()["code"] == "request_validation_failed"


def test_the_last_page_sends_no_link(admin_client: TestClient) -> None:
    _seed_requests(admin_client, 1)
    response = admin_client.get(_QUEUE, params={"status": "pending"})
    assert response.json()["next_page_token"] is None
    assert "link" not in response.headers


def test_a_malformed_run_id_is_a_400_not_a_500(admin_client: TestClient) -> None:
    """The run-ownership gate parsed the id as a string, so a malformed one
    reached the control plane's UUID parse; it is typed as the route types it."""
    response = admin_client.get("/api/v1/runs/not-a-run/incidents")
    assert response.status_code == 400
    assert response.json()["code"] == "request_validation_failed"
