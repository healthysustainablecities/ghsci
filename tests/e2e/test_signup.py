"""Tier 5 — an approved address creates its own account (§4.5).

``POST /auth/signup`` answers one 202 whatever the address, and mails a
confirmation link only to an address with a live member approval and no
account. ``POST /auth/signup/confirm`` turns that link into a member account
and a session.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient

import ghsci.api.routes.auth as auth_routes
from ghsci.auth.errors import RateLimitedError
from ghsci.auth.mail import DeliveryReport, Invitation
from ghsci.auth.passwords import hash_token
from ghsci.storage.ids import AuthUserId, new_row_id
from tests.e2e import test_admin_approvals as approvals

pytestmark = pytest.mark.e2e

# The approvals module's fixture, reused: an enforced app with a signed-in,
# TOTP-confirmed administrator.
make_admin = approvals.make_admin

_SIGNUP = "/api/v1/auth/signup"
_CONFIRM = "/api/v1/auth/signup/confirm"
_PASSWORD = "a-brand-new-passphrase-77"


class Recording:
    def __init__(self) -> None:
        self.sent: list[Invitation] = []

    def deliver(self, invitation: Invitation) -> DeliveryReport:
        self.sent.append(invitation)
        return DeliveryReport("relay_sent")


class Portal:
    """The administrator plus an anonymous browser on the same app."""

    def __init__(self, admin: approvals.Admin, mail: Recording) -> None:
        self.admin = admin
        self.mail = mail
        self.app = admin.client.app
        self.visitor = TestClient(self.app, raise_server_exceptions=False)

    def approve(self, email: str) -> str:
        assert self.admin.outcomes([email]) == [(email, "approved")]
        (row,) = [
            i
            for i in self.admin.invites(email)
            if i["accepted_at"] is None and i["revoked_at"] is None
        ]
        return str(row["id"])

    def revoke(self, invite_id: str) -> None:
        deleted = self.admin.client.delete(f"/api/v1/admin/invites/{invite_id}")
        assert deleted.status_code == 204, deleted.text

    def signup(self, email: str, password: str = _PASSWORD, **body: Any) -> Any:
        return self.visitor.post(
            _SIGNUP, json={"email": email, "password": password, **body}
        )

    def signup_from(self, host: str, email: str, password: str = _PASSWORD) -> Any:
        """The same request from another client address."""
        client = TestClient(
            self.app, raise_server_exceptions=False, client=(host, 50000)
        )
        return client.post(_SIGNUP, json={"email": email, "password": password})

    def token(self, index: int = -1) -> str:
        match = re.search(r"#token=([A-Za-z0-9_\-]+)", self.mail.sent[index].invite_url)
        assert match
        return match.group(1)

    def confirm(
        self,
        token: str,
        client: TestClient | None = None,
        *,
        password: str = _PASSWORD,
    ) -> Any:
        return (client or TestClient(self.app, raise_server_exceptions=False)).post(
            _CONFIRM, json={"token": token, "password": password}
        )

    def users(self, email: str) -> int:
        with self.admin.store.repository() as repo:
            return 0 if repo.get_user_by_email(email) is None else 1


@pytest.fixture
def make_portal(make_admin: Callable[..., approvals.Admin]) -> Callable[..., Portal]:
    def build(*, signup_enabled: bool = True, **settings: Any) -> Portal:
        admin = make_admin(**settings)
        mail = Recording()
        state = admin.client.app.state  # type: ignore[attr-defined]
        state.auth_runtime = replace(
            state.auth_runtime, signup_enabled=signup_enabled, invitations=mail
        )
        return Portal(admin, mail)

    return build


@pytest.fixture
def portal(make_portal: Callable[..., Portal]) -> Portal:
    return make_portal()


def _accepted(response: Any) -> None:
    assert response.status_code == 202, response.text
    assert response.json() == {"status": "accepted"}


def _invalid_link(response: Any) -> None:
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "signup_link_invalid"


def _queue(portal: Portal) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = portal.admin.client.get(
        "/api/v1/admin/access-requests"
    ).json()["items"]
    return items


# --- POST /auth/signup ------------------------------------------------


def test_approved_address_gets_one_mail(portal: Portal) -> None:
    portal.approve("ada@x.it")

    _accepted(portal.signup("ada@x.it"))

    (mail,) = portal.mail.sent
    assert mail.purpose == "signup_confirmation"
    assert mail.email == "ada@x.it"
    assert "/signup/confirm#token=" in mail.invite_url
    assert _queue(portal) == []


def test_unknown_address_becomes_access_request(portal: Portal) -> None:
    _accepted(portal.signup("stranger@x.it"))

    assert portal.mail.sent == []
    (item,) = _queue(portal)
    assert item["email"] == "stranger@x.it"
    assert item["note"] is None


def test_unknown_address_with_requests_disabled_leaves_nothing(
    make_portal: Callable[..., Portal],
) -> None:
    portal = make_portal(access_requests_enabled=False)

    _accepted(portal.signup("stranger@x.it"))

    assert portal.mail.sent == []
    with portal.admin.store.repository() as repo:
        assert repo.list_access_requests_for_email("stranger@x.it") == []


def test_existing_member_is_mailed_that_they_have_an_account(portal: Portal) -> None:
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))
    assert portal.confirm(portal.token()).status_code == 200
    portal.mail.sent.clear()

    _accepted(portal.signup("ada@x.it", "another-long-passphrase-9"))

    (mail,) = portal.mail.sent
    assert mail.purpose == "signup_existing_account"
    assert mail.invite_url.endswith("/login")
    assert _queue(portal) == []
    # The password typed there changes nothing.
    login = portal.visitor.post(
        "/api/v1/auth/login", json={"email": "ada@x.it", "password": _PASSWORD}
    )
    assert login.status_code == 200


@pytest.mark.parametrize(
    ("role", "purpose"), [("admin", "invite"), ("member", "account_recovery")]
)
def test_admin_or_recovery_invite_gets_nothing(
    portal: Portal, role: Any, purpose: Any
) -> None:
    portal.admin.seed_invite("ada@x.it", role=role, purpose=purpose)

    _accepted(portal.signup("ada@x.it"))

    assert portal.mail.sent == []


def test_expired_or_revoked_approval_gets_nothing(portal: Portal) -> None:
    portal.admin.seed_invite("old@x.it", expired=True)
    revoked = portal.approve("gone@x.it")
    portal.revoke(revoked)

    _accepted(portal.signup("old@x.it"))
    _accepted(portal.signup("gone@x.it"))

    assert portal.mail.sent == []


def test_weak_password_is_400(portal: Portal) -> None:
    portal.approve("ada@x.it")

    response = portal.signup("ada@x.it", password="short")

    assert response.status_code == 400
    assert response.json()["code"] == "password_policy"
    assert portal.mail.sent == []


def test_signup_disabled_is_404(make_portal: Callable[..., Portal]) -> None:
    portal = make_portal(signup_enabled=False)

    assert portal.signup("ada@x.it").status_code == 404


def test_signup_disabled_by_default(make_admin: Callable[..., Any]) -> None:
    """Mail mode ``manual`` (the default) leaves sign-up off."""
    admin = make_admin()
    anonymous = TestClient(admin.client.app, raise_server_exceptions=False)

    response = anonymous.post(_SIGNUP, json={"email": "a@x.it", "password": _PASSWORD})

    assert response.status_code == 404


def test_honeypot_no_mail(portal: Portal) -> None:
    portal.approve("ada@x.it")

    _accepted(portal.signup("ada@x.it", company="Acme"))

    assert portal.mail.sent == []


def test_per_address_limit_silently_stops_mail(portal: Portal) -> None:
    portal.approve("ada@x.it")

    for _ in range(4):
        _accepted(portal.signup("ada@x.it"))

    assert len(portal.mail.sent) == 3
    # The fourth did not replace the pending row: the third link still works.
    assert portal.confirm(portal.token()).status_code == 200


def test_ip_limit_429(make_portal: Callable[..., Portal]) -> None:
    portal = make_portal(signup_max_per_ip_per_hour=2)

    _accepted(portal.signup("a@x.it"))
    _accepted(portal.signup("b@x.it"))
    response = portal.signup("c@x.it")

    assert response.status_code == 429
    assert response.json()["code"] == "rate_limited"


def test_signup_normalizes_email(portal: Portal) -> None:
    portal.approve("ada@example.org")

    _accepted(portal.signup(" Ada@Example.org "))

    (mail,) = portal.mail.sent
    assert mail.email == "ada@example.org"
    assert portal.confirm(portal.token()).json()["email"] == "ada@example.org"


def test_mail_sent_from_background_task(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduled: list[Callable[..., Any]] = []
    original = BackgroundTasks.add_task

    def spy(self: BackgroundTasks, func: Callable[..., Any], *a: Any, **k: Any) -> None:
        scheduled.append(func)
        original(self, func, *a, **k)

    monkeypatch.setattr(BackgroundTasks, "add_task", spy)
    portal.approve("ada@x.it")

    _accepted(portal.signup("ada@x.it"))

    assert scheduled == [auth_routes._complete_signup]
    assert len(portal.mail.sent) == 1


def test_providers_reports_signup_flag(portal: Portal) -> None:
    assert portal.visitor.get("/api/v1/auth/providers").json()["signup"] is True

    state = portal.app.state  # type: ignore[attr-defined]
    state.auth_runtime = replace(state.auth_runtime, signup_enabled=False)
    assert portal.visitor.get("/api/v1/auth/providers").json()["signup"] is False


# --- POST /auth/signup/confirm ----------------------------------------


def test_confirm_creates_member_and_signs_in(portal: Portal) -> None:
    invite_id = portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))
    browser = TestClient(portal.app, raise_server_exceptions=False)

    response = portal.confirm(portal.token(), browser)

    assert response.status_code == 200, response.text
    assert response.json()["role"] == "member"
    assert response.json()["mfa_required"] is False
    assert response.headers["cache-control"] == "no-store"
    assert "ghsci_session" in response.headers["set-cookie"]
    me = browser.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["email"] == "ada@x.it"
    # Nothing is made on the account's behalf: the first-project page shows
    # only to an account with no projects (21_MULTI_USER.md §6.4).
    assert browser.get("/api/v1/projects").json() == []
    (row,) = [i for i in portal.admin.invites("ada@x.it") if i["id"] == invite_id]
    assert row["accepted_at"] is not None
    login = TestClient(portal.app).post(
        "/api/v1/auth/login", json={"email": "ada@x.it", "password": _PASSWORD}
    )
    assert login.status_code == 200


def test_confirm_twice(portal: Portal) -> None:
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))

    assert portal.confirm(portal.token()).status_code == 200
    _invalid_link(portal.confirm(portal.token()))
    assert portal.users("ada@x.it") == 1


def test_unknown_token_refused(portal: Portal) -> None:
    _invalid_link(portal.confirm("not-a-token"))


def test_expired_link_refused(portal: Portal, monkeypatch: pytest.MonkeyPatch) -> None:
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))
    later = datetime.now(UTC) + timedelta(hours=24, minutes=1)
    monkeypatch.setattr(auth_routes, "utcnow", lambda: later)

    _invalid_link(portal.confirm(portal.token()))
    assert portal.users("ada@x.it") == 0


def test_older_link_still_works_after_new_request(portal: Portal) -> None:
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))
    first = portal.token()
    _accepted(portal.signup("ada@x.it"))

    assert portal.confirm(first).status_code == 200


def test_attacker_request_keeps_victims_link(portal: Portal) -> None:
    portal.approve("v@x.it")
    _accepted(portal.signup("v@x.it", password="victims-own-passphrase-1"))
    victim = portal.token()

    _accepted(
        portal.signup_from("6.6.6.6", "V@X.IT", password="attackers-passphrase-22")
    )

    assert (
        portal.confirm(victim, password="victims-own-passphrase-1").status_code == 200
    )


def test_attacker_cannot_exhaust_victims_mail_quota(portal: Portal) -> None:
    portal.approve("v@x.it")
    for _ in range(3):
        _accepted(portal.signup_from("6.6.6.6", "v@x.it"))
    sent = len(portal.mail.sent)

    _accepted(portal.signup("v@x.it", password="victims-own-passphrase-1"))

    assert len(portal.mail.sent) == sent + 1
    assert (
        portal.confirm(portal.token(), password="victims-own-passphrase-1").status_code
        == 200
    )


def test_links_from_many_sources_all_stay_live(portal: Portal) -> None:
    """No eviction: requests typed by others never push the colleague's link
    out. Only a confirm cancels the siblings."""
    portal.approve("ada@x.it")
    for n in range(5):
        _accepted(portal.signup_from(f"10.0.0.{n}", "ada@x.it"))
    tokens = [portal.token(i) for i in range(5)]

    with portal.admin.store.repository() as repo:
        rows = [repo.get_pending_signup_by_token_hash(hash_token(t)) for t in tokens]
    assert all(row is not None and row.consumed_at is None for row in rows)
    assert portal.confirm(tokens[0]).status_code == 200
    with portal.admin.store.repository() as repo:
        rows = [repo.get_pending_signup_by_token_hash(hash_token(t)) for t in tokens]
    assert all(row is not None and row.consumed_at is not None for row in rows)


def test_confirm_cancels_sibling_links(portal: Portal) -> None:
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))
    first = portal.token()
    _accepted(portal.signup("ada@x.it"))

    assert portal.confirm(portal.token()).status_code == 200

    with portal.admin.store.repository() as repo:
        sibling = repo.get_pending_signup_by_token_hash(hash_token(first))
    assert sibling is not None and sibling.consumed_at is not None


def test_all_sources_ceiling_per_address(portal: Portal) -> None:
    portal.approve("ada@x.it")

    for n in range(21):
        _accepted(portal.signup_from(f"10.0.0.{n}", "ada@x.it"))

    assert len(portal.mail.sent) == 20


def test_reissued_approval_kills_old_link(portal: Portal) -> None:
    first = portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))
    old = portal.token()
    portal.revoke(first)
    portal.approve("ada@x.it")

    _invalid_link(portal.confirm(old))
    assert portal.users("ada@x.it") == 0


def test_confirm_after_google_account_refused(portal: Portal) -> None:
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))
    with portal.admin.store.repository() as repo:
        repo.create_user(
            user_id=AuthUserId(new_row_id()),
            email="ada@x.it",
            email_normalized="ada@x.it",
            email_verified=True,
            display_name=None,
            password_hash=None,
            role="member",
            created_at=datetime.now(UTC),
        )

    _invalid_link(portal.confirm(portal.token()))
    with portal.admin.store.repository() as repo:
        users = [u for u in repo.list_users() if u.email_normalized == "ada@x.it"]
    assert len(users) == 1


# --- the password, asked again on confirm (owner decision 2026-12-18) ---


def test_wrong_password_refused_and_link_kept(portal: Portal) -> None:
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))

    _invalid_link(portal.confirm(portal.token(), password="not-the-one-chosen-0"))

    assert portal.users("ada@x.it") == 0
    assert portal.confirm(portal.token()).status_code == 200


def test_missing_password_is_400(portal: Portal) -> None:
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))

    response = portal.visitor.post(_CONFIRM, json={"token": portal.token()})

    assert response.status_code == 400


def test_wrong_passwords_limited_per_link(portal: Portal) -> None:
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))

    for _ in range(5):
        _invalid_link(portal.confirm(portal.token(), password="guess-guess-guess-1"))
    response = portal.confirm(portal.token())

    assert response.status_code == 429
    assert response.json()["code"] == "rate_limited"
    assert portal.users("ada@x.it") == 0


def test_dead_token_pays_no_argon2(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A random, used or expired token is refused before any Argon2 work: the
    token is 256-bit, so there is no oracle to hide, and an unbounded stream
    of junk tokens must not hold the Argon2 permits."""
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))
    used = portal.token()
    assert portal.confirm(used).status_code == 200
    runtime = portal.app.state.auth_runtime  # type: ignore[attr-defined]
    calls: list[str] = []
    monkeypatch.setattr(
        runtime.passwords, "dummy_verify", lambda: calls.append("dummy")
    )
    monkeypatch.setattr(
        runtime.passwords, "verify", lambda *a: calls.append("verify") or False
    )

    _invalid_link(portal.confirm("not-a-token"))
    _invalid_link(portal.confirm(used))

    assert calls == []


# --- adversarial-review fixes -------------------------------------------


def test_argon2_saturation_on_signup_is_429(portal: Portal) -> None:
    runtime = portal.app.state.auth_runtime  # type: ignore[attr-defined]

    class Busy:
        def hash(self, password: str) -> str:
            raise RateLimitedError(retry_after_s=5)

    portal.app.state.auth_runtime = replace(  # type: ignore[attr-defined]
        runtime, passwords=Busy()
    )

    response = portal.signup("nobody@x.it")

    assert response.status_code == 429, response.text
    assert response.json()["code"] == "rate_limited"
    assert "retry-after" in response.headers


def _restrict_domains(portal: Portal, *domains: str) -> None:
    state = portal.app.state  # type: ignore[attr-defined]
    runtime = state.auth_runtime
    state.auth_runtime = replace(
        runtime,
        settings=runtime.settings.model_copy(
            update={"allowed_email_domains": list(domains)}
        ),
    )


def test_signup_outside_allowed_domains_is_an_access_request(portal: Portal) -> None:
    portal.approve("ada@x.it")
    _restrict_domains(portal, "other.org")

    _accepted(portal.signup("ada@x.it"))

    assert portal.mail.sent == []
    (item,) = _queue(portal)
    assert item["email"] == "ada@x.it"


def test_confirm_outside_allowed_domains_refused(portal: Portal) -> None:
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it"))
    _restrict_domains(portal, "other.org")

    _invalid_link(portal.confirm(portal.token()))
    assert portal.users("ada@x.it") == 0


def test_signup_spends_one_unit_whatever_the_address(
    portal: Portal,
) -> None:
    """One up-front charge for every /signup — its own per-IP bucket and the
    shared access-request ceiling — so the quota cannot tell an approved
    address from another."""
    portal.approve("ada@x.it")
    runtime = portal.app.state.auth_runtime  # type: ignore[attr-defined]

    def remaining() -> tuple[int, int, int]:
        now = datetime.now(UTC)
        return (
            runtime.limiter_signup_ip.state("testclient", now).remaining,
            runtime.limiter_access_requests_global.state("*", now).remaining,
            runtime.limiter_access_requests.state("testclient", now).remaining,
        )

    before = remaining()
    _accepted(portal.signup("ada@x.it"))
    approved = remaining()
    _accepted(portal.signup("stranger@x.it"))
    unknown = remaining()

    assert [b - a for a, b in zip(approved, before, strict=True)] == [1, 1, 0]
    assert [b - a for a, b in zip(unknown, approved, strict=True)] == [1, 1, 0]


# --- round-3 adversarial-review fixes -----------------------------------

_ACCESS = "/api/v1/auth/access-requests"


def _quota_fields(response: Any) -> tuple[str, str]:
    """The RateLimit fields, minus the reset times (a clock, not the address)."""
    return (
        response.headers.get("ratelimit-policy", ""),
        re.sub(r";t=\d+", "", response.headers.get("ratelimit", "")),
    )


def test_rate_limit_fields_match_for_approved_and_unknown(portal: Portal) -> None:
    """Fresh clients, one per address: the same fields on /signup and on
    /auth/access-requests, whether the address is approved or not."""
    portal.approve("ada@x.it")

    def post(host: str, path: str, body: dict[str, Any]) -> Any:
        client = TestClient(
            portal.app, raise_server_exceptions=False, client=(host, 50000)
        )
        response = client.post(path, json=body)
        _accepted(response)
        return response

    for path, extra in ((_SIGNUP, {"password": _PASSWORD}), (_ACCESS, {})):
        approved = post(f"10.0.{len(path)}.1", path, {"email": "ada@x.it", **extra})
        unknown = post(f"10.0.{len(path)}.2", path, {"email": "who@x.it", **extra})
        assert _quota_fields(approved) == _quota_fields(unknown)
        assert _quota_fields(approved)[0], path


def test_weak_password_spends_no_quota(make_portal: Callable[..., Portal]) -> None:
    """A colleague behind a shared address mistyping a weak password must not
    use up the sign-up quota for everyone behind it."""
    portal = make_portal(signup_max_per_ip_per_hour=1)

    for _ in range(3):
        assert portal.signup("a@x.it", password="short").status_code == 400
    _accepted(portal.signup("a@x.it"))
    assert portal.signup("a@x.it").status_code == 429


def test_signup_has_its_own_per_ip_bucket(make_portal: Callable[..., Portal]) -> None:
    portal = make_portal(access_request_max_per_ip_per_hour=1)

    for _ in range(3):
        _accepted(portal.signup("a@x.it"))
    _accepted(portal.visitor.post(_ACCESS, json={"email": "b@x.it"}))
    assert portal.visitor.post(_ACCESS, json={"email": "c@x.it"}).status_code == 429


def test_nfd_password_signs_up_confirms_and_logs_in(portal: Portal) -> None:
    nfc = "café correct horse battery"
    nfd = "café correct horse battery"
    portal.approve("ada@x.it")
    _accepted(portal.signup("ada@x.it", password=nfd))

    assert portal.confirm(portal.token(), password=nfd).status_code == 200
    for typed in (nfc, nfd):
        login = TestClient(portal.app).post(
            "/api/v1/auth/login", json={"email": "ada@x.it", "password": typed}
        )
        assert login.status_code == 200, login.text


@pytest.mark.parametrize("address", ["ada@x.it", "who@x.it", "member"])
def test_handler_writes_nothing_itself(
    portal: Portal, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    """The address lookup and every write happen in the background task, so
    no answer's timing depends on whether (or what) the database wrote."""
    portal.approve("ada@x.it")
    if address == "member":
        _accepted(portal.signup("ada@x.it"))
        assert portal.confirm(portal.token()).status_code == 200
        address = "ada@x.it"
    store = portal.app.state.auth_runtime.store  # type: ignore[attr-defined]
    opened: list[str] = []
    original_repository = store.repository
    monkeypatch.setattr(
        store,
        "repository",
        lambda *a, **k: opened.append("repo") or original_repository(*a, **k),
    )
    at_schedule: list[tuple[Callable[..., Any], int]] = []
    original = BackgroundTasks.add_task

    def spy(self: BackgroundTasks, func: Callable[..., Any], *a: Any, **k: Any) -> None:
        at_schedule.append((func, len(opened)))
        original(self, func, *a, **k)

    monkeypatch.setattr(BackgroundTasks, "add_task", spy)

    _accepted(portal.signup(address))

    assert at_schedule == [(auth_routes._complete_signup, 0)]
    assert opened  # the task did the work


def test_junk_tokens_leave_no_limiter_entry(portal: Portal) -> None:
    runtime = portal.app.state.auth_runtime  # type: ignore[attr-defined]

    for i in range(5):
        _invalid_link(portal.confirm(f"junk-{i}"))

    assert len(runtime.limiter_signup_confirm._buckets) == 0


def test_background_audit_keeps_request_id(
    portal: Portal, caplog: pytest.LogCaptureFixture
) -> None:
    portal.approve("ada@x.it")

    with caplog.at_level("INFO", logger="ghsci.auth.audit"):
        response = portal.signup("ada@x.it")

    _accepted(response)
    records = [r.audit for r in caplog.records if hasattr(r, "audit")]
    by_event = {r["event"]: r for r in records}
    assert by_event["auth.signup.request"]["reason"] == "pending"
    assert by_event["auth.signup.request"]["request_id"]
    assert by_event["auth.signup.mail"]["request_id"]
