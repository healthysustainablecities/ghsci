"""Tier 5 — a forgotten password, reset by mail (§4.5)."""

from __future__ import annotations

import re
import threading
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

import ghsci.api.routes.auth as auth_routes
from tests.e2e import test_signup as signup

pytestmark = pytest.mark.e2e

make_admin = signup.make_admin
make_portal = signup.make_portal
portal = signup.portal

Portal = signup.Portal
_RESET = "/api/v1/auth/password-reset"
_CONFIRM = "/api/v1/auth/password-reset/confirm"
_NEW = "a-second-brand-new-passphrase"


@pytest.fixture
def member(portal: Portal) -> Portal:
    portal.approve("ada@x.it")
    assert portal.signup("ada@x.it").status_code == 202
    assert portal.confirm(portal.token()).status_code == 200
    portal.mail.sent.clear()
    return portal


def _browser(portal: Portal, host: str = "testclient") -> TestClient:
    return TestClient(portal.app, raise_server_exceptions=False, client=(host, 50000))


def _ask(portal: Portal, email: str = "ada@x.it", host: str = "testclient") -> None:
    response = _browser(portal, host).post(_RESET, json={"email": email})
    assert response.status_code == 202, response.text
    assert response.json() == {"status": "accepted"}


def _token(portal: Portal, index: int = -1) -> str:
    match = re.search(
        r"/reset-password#token=(.+)$", portal.mail.sent[index].invite_url
    )
    assert match
    return match.group(1)


def _use(portal: Portal, token: str, password: str = _NEW) -> Any:
    return _browser(portal).post(_CONFIRM, json={"token": token, "password": password})


def _login(portal: Portal, password: str, email: str = "ada@x.it") -> int:
    return (
        _browser(portal)
        .post("/api/v1/auth/login", json={"email": email, "password": password})
        .status_code
    )


def _refused(response: Any) -> None:
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "reset_link_invalid"


def test_reset_sets_the_password_and_signs_in(member: Portal) -> None:
    old = _browser(member)
    old.post("/api/v1/auth/login", json={"email": "ada@x.it", "password": "x"})
    assert (
        old.post(
            "/api/v1/auth/login",
            json={"email": "ada@x.it", "password": signup._PASSWORD},
        ).status_code
        == 200
    )

    _ask(member, "ADA@x.it")
    (mail,) = member.mail.sent
    assert mail.purpose == "password_reset" and mail.email == "ada@x.it"
    fresh = _browser(member)
    done = fresh.post(_CONFIRM, json={"token": _token(member), "password": _NEW})

    assert done.status_code == 200, done.text
    assert fresh.get("/api/v1/auth/me").status_code == 200
    # Every earlier session and the old password are gone.
    assert old.get("/api/v1/auth/me").status_code == 401
    assert _login(member, signup._PASSWORD) == 401
    assert _login(member, _NEW) == 200


def test_a_link_works_once_and_ends_its_siblings(member: Portal) -> None:
    _ask(member)
    _ask(member)
    first, second = _token(member, 0), _token(member, 1)
    # Asking again does not cancel the link already sent.
    assert _use(member, first).status_code == 200

    _refused(_use(member, first, "a-third-brand-new-passphrase"))
    _refused(_use(member, second, "a-third-brand-new-passphrase"))
    assert _login(member, _NEW) == 200


def test_unknown_or_unconfirmed_address_gets_no_mail(portal: Portal) -> None:
    portal.approve("new@x.it")
    _ask(portal, "stranger@x.it")
    _ask(portal, "new@x.it")
    assert portal.mail.sent == []


def test_disabled_account_gets_no_mail_and_its_link_dies(member: Portal) -> None:
    _ask(member)
    token = _token(member)
    with member.admin.store.repository() as repo:
        user = repo.get_user_by_email("ada@x.it")
        assert user is not None
    disabled = member.admin.client.patch(
        f"/api/v1/admin/users/{user.id}", json={"status": "disabled"}
    )
    assert disabled.status_code == 200, disabled.text

    _refused(_use(member, token))
    _ask(member)
    assert len(member.mail.sent) == 1


def test_weak_password_keeps_the_link(member: Portal) -> None:
    _ask(member)
    assert _use(member, _token(member), "short").json()["code"] == "password_policy"
    assert _use(member, _token(member)).status_code == 200


def test_expired_and_junk_links_are_refused(
    member: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ask(member)
    _refused(_use(member, "junk"))
    _refused(_use(member, _token(member)[:-1] + "x"))
    later = auth_routes.utcnow() + timedelta(hours=1, minutes=1)
    monkeypatch.setattr(auth_routes, "utcnow", lambda: later)
    _refused(_use(member, _token(member)))


def test_administrator_still_needs_the_authenticator(portal: Portal) -> None:
    with portal.admin.store.repository() as repo:
        (admin,) = [u for u in repo.list_users() if u.role == "admin"]
    _ask(portal, admin.email)
    browser = _browser(portal)
    done = browser.post(_CONFIRM, json={"token": _token(portal), "password": _NEW})
    assert done.status_code == 200, done.text
    assert done.json()["mfa_required"] is True
    assert browser.get("/api/v1/admin/users").status_code in (401, 403)


def test_administrator_without_authenticator_gets_no_mail(portal: Portal) -> None:
    with portal.admin.store.repository() as repo:
        repo.create_user(
            user_id=auth_routes.AuthUserId(auth_routes.new_row_id()),
            email="new-admin@x.it",
            email_normalized="new-admin@x.it",
            email_verified=True,
            display_name=None,
            password_hash=None,
            role="admin",
            created_at=auth_routes.utcnow(),
        )
    _ask(portal, "new-admin@x.it")
    assert portal.mail.sent == []


def test_a_stranger_cannot_use_up_the_owners_mails(member: Portal) -> None:
    for _ in range(5):
        _ask(member, host="203.0.113.9")
    assert len(member.mail.sent) == 3
    _ask(member, host="198.51.100.7")
    assert len(member.mail.sent) == 4


def test_off_without_mail(make_portal: Any) -> None:
    portal = make_portal(signup_enabled=False)
    assert portal.visitor.post(_RESET, json={"email": "a@x.it"}).status_code == 404


def _reset_during_the_next_password_check(
    member: Portal, monkeypatch: pytest.MonkeyPatch
) -> list[int]:
    """The owner's reset commits after the next check of a right password and
    before what that check was for is written."""
    _ask(member)
    token = _token(member)
    passwords = member.app.state.auth_runtime.passwords
    verify = passwords.verify
    resets: list[int] = []

    def racing(password_hash: str, password: str) -> bool:
        ok: bool = verify(password_hash, password)
        if ok and not resets:
            thread = threading.Thread(
                target=lambda: resets.append(_use(member, token).status_code)
            )
            thread.start()
            thread.join()
        return ok

    monkeypatch.setattr(passwords, "verify", racing)
    return resets


def test_a_sign_in_racing_the_reset_gets_no_session(
    member: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    resets = _reset_during_the_next_password_check(member, monkeypatch)
    assert _login(member, signup._PASSWORD) == 401
    assert resets == [200]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/v1/auth/password", {"new_password": "the-intruders-own-passphrase"}),
        ("/api/v1/auth/tokens", {"name": "t", "scopes": ["projects:read"]}),
    ],
)
def test_an_intruders_change_racing_the_reset_is_refused(
    member: Portal, monkeypatch: pytest.MonkeyPatch, path: str, body: dict[str, Any]
) -> None:
    intruder = _browser(member)
    credentials = {"email": "ada@x.it", "password": signup._PASSWORD}
    assert intruder.post("/api/v1/auth/login", json=credentials).status_code == 200
    resets = _reset_during_the_next_password_check(member, monkeypatch)

    refused = intruder.post(path, json={**body, "current_password": signup._PASSWORD})

    assert resets == [200]
    assert refused.status_code == 401, refused.text
    assert _login(member, _NEW) == 200


def test_a_stored_fingerprint_is_not_a_link(member: Portal) -> None:
    """The user-agent hash in ``auth.sqlite`` signs text the client chose."""
    sessions = member.app.state.auth_runtime.sessions
    for text in ("password-reset", "x"):
        assert sessions.fingerprint(text) != sessions.sign_reset(text)


@pytest.mark.parametrize("purpose", ["account_recovery", "invite"])
def test_an_earlier_invitation_ends_with_the_reset(
    member: Portal, purpose: str
) -> None:
    minted = member.admin.client.post(
        "/api/v1/admin/invites",
        json={"email": "ada@x.it", "role": "member", "purpose": purpose},
    )
    raw = minted.json()["invite_url"].split("token=")[1]
    member.mail.sent.clear()
    _ask(member)
    assert _use(member, _token(member)).status_code == 200

    late = _browser(member).post(
        "/api/v1/auth/invites/accept",
        json={"token": raw, "password": "a-third-brand-new-passphrase"},
    )
    assert late.status_code == 400


def test_a_malformed_password_says_nothing_about_the_address(member: Portal) -> None:
    for email in ("ada@x.it", "stranger@x.it"):
        answer = _browser(member).post(
            "/api/v1/auth/login",
            content=f'{{"email":"{email}","password":"x\\ud800"}}',
            headers={"content-type": "application/json"},
        )
        assert answer.status_code == 401, email


def test_an_authenticator_check_racing_the_reset_gets_no_session(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    with portal.admin.store.repository() as repo:
        (admin,) = [u for u in repo.list_users() if u.role == "admin"]
    _ask(portal, admin.email)
    assert _use(portal, _token(portal), signup._PASSWORD).status_code == 200
    intruder = _browser(portal)
    credentials = {"email": admin.email, "password": signup._PASSWORD}
    assert intruder.post("/api/v1/auth/login", json=credentials).status_code == 200
    _ask(portal, admin.email)

    def right_code_after_the_reset(*args: object, **kwargs: object) -> bool:
        assert _use(portal, _token(portal)).status_code == 200
        return True

    totp = portal.app.state.auth_runtime.totp
    monkeypatch.setattr(totp, "verify_code", right_code_after_the_reset)

    refused = intruder.post("/api/v1/auth/totp/verify", json={"code": "123456"})

    assert refused.status_code == 401, refused.text
    assert intruder.get("/api/v1/auth/me").status_code == 401
