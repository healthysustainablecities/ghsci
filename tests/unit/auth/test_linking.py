"""Tier 2 — §4.7 account linking, table-driven.

Pure rules, so every branch is a plain call. These are the cases where "sign
in with Google" either does or does not become "take over someone else's
account", including every GitHub private/unverified-email shape.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from ghsci.auth.linking import (
    CreateFromInvite,
    LinkContext,
    LinkToExisting,
    LoginExisting,
    ProviderIdentity,
    Refuse,
    decide,
)
from ghsci.storage.ids import AuthInviteId, AuthUserId
from ghsci.storage.interfaces.identity import AuthInvite

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 8, 9, 12, 0, 0, tzinfo=UTC)
_USER = AuthUserId(uuid.uuid4())
_OTHER = AuthUserId(uuid.uuid4())


def _identity(
    email: str | None = "a@x.it", *, provider: str = "google"
) -> ProviderIdentity:
    return ProviderIdentity(
        provider=provider,  # type: ignore[arg-type]
        provider_account_id="subject-1",
        email_normalized=email,
    )


def _invite(
    email: str = "a@x.it",
    *,
    accepted: bool = False,
    revoked: bool = False,
    expired: bool = False,
    role: str = "member",
    purpose: str = "invite",
) -> AuthInvite:
    return AuthInvite(
        id=AuthInviteId(uuid.uuid4()),
        email_normalized=email,
        role=role,  # type: ignore[arg-type]
        purpose=purpose,  # type: ignore[arg-type]
        created_at=_NOW - timedelta(days=1),
        expires_at=_NOW - timedelta(hours=1) if expired else _NOW + timedelta(days=6),
        accepted_at=_NOW if accepted else None,
        revoked_at=_NOW if revoked else None,
    )


def _ctx(**kwargs: object) -> LinkContext:
    base: dict[str, object] = {
        "linked_user_id": None,
        "user_id_by_email": None,
        "invite": None,
        "allowed_email_domains": (),
    }
    base.update(kwargs)
    return LinkContext(**base)  # type: ignore[arg-type]


# --- rule 1: subject id is the primary key of identity ---------------


def test_already_linked_logs_in_regardless_of_current_email() -> None:
    # A provider rename must not lock the user out, and must not be able to
    # re-point the link at a different account.
    decision = decide(
        _identity("renamed@x.it"),
        _ctx(linked_user_id=_USER, user_id_by_email=_OTHER),
        now=_NOW,
    )
    assert decision == LoginExisting(_USER)


# --- rule 2: only a verified email counts ----------------------------


def test_no_verified_email_is_refused_never_guessed() -> None:
    # GitHub with a private or unverified primary address, or Google with
    # email_verified=false: the service layer passes None, and we must NOT
    # invent a placeholder such as login@users.noreply.github.com.
    decision = decide(_identity(None, provider="github"), _ctx(), now=_NOW)
    assert isinstance(decision, Refuse)
    assert decision.code == "no_verified_email"


def test_no_verified_email_refused_even_with_a_matching_invite() -> None:
    decision = decide(
        _identity(None, provider="github"), _ctx(invite=_invite("a@x.it")), now=_NOW
    )
    assert isinstance(decision, Refuse) and decision.code == "no_verified_email"


# --- rule 3: same verified email ⇒ same account ----------------------


def test_matching_verified_email_links_to_the_existing_account() -> None:
    decision = decide(_identity("a@x.it"), _ctx(user_id_by_email=_USER), now=_NOW)
    assert decision == LinkToExisting(_USER, "a@x.it")


# --- rules 4/5: invite-only signup, invite address is binding --------


def test_unknown_account_without_an_invite_is_refused() -> None:
    decision = decide(_identity("new@x.it"), _ctx(), now=_NOW)
    assert isinstance(decision, Refuse) and decision.code == "not_approved"


def test_unknown_account_with_a_matching_invite_creates() -> None:
    invite = _invite("new@x.it")
    decision = decide(_identity("new@x.it"), _ctx(invite=invite), now=_NOW)
    assert decision == CreateFromInvite(invite.id, "new@x.it")


def test_invite_for_a_different_address_cannot_be_redeemed() -> None:
    # The attack this closes: accepting someone else's invitation with your
    # own Google account (§4.6).
    decision = decide(
        _identity("attacker@x.it"), _ctx(invite=_invite("victim@x.it")), now=_NOW
    )
    assert isinstance(decision, Refuse) and decision.code == "invite_email_mismatch"


@pytest.mark.parametrize("state", ["accepted", "revoked", "expired"])
def test_a_dead_invite_does_not_create(state: str) -> None:
    invite = _invite("new@x.it", **{state: True})  # type: ignore[arg-type]
    decision = decide(_identity("new@x.it"), _ctx(invite=invite), now=_NOW)
    assert isinstance(decision, Refuse) and decision.code == "invite_required"


# --- approvals: a live member invitation matched by verified email --


def test_approval_creates_member_without_a_link() -> None:
    approval = _invite("new@x.it")
    decision = decide(_identity("new@x.it"), _ctx(approval=approval), now=_NOW)
    assert decision == CreateFromInvite(approval.id, "new@x.it", via_approval=True)


def test_stale_link_falls_back_to_approval() -> None:
    approval = _invite("new@x.it")
    decision = decide(
        _identity("new@x.it"),
        _ctx(invite=_invite("new@x.it", expired=True), approval=approval),
        now=_NOW,
    )
    assert decision == CreateFromInvite(approval.id, "new@x.it", via_approval=True)


def test_mismatched_link_falls_back_to_approval() -> None:
    approval = _invite("new@x.it")
    decision = decide(
        _identity("new@x.it"),
        _ctx(invite=_invite("other@x.it"), approval=approval),
        now=_NOW,
    )
    assert decision == CreateFromInvite(approval.id, "new@x.it", via_approval=True)


@pytest.mark.parametrize(
    "approval",
    [
        _invite("new@x.it", expired=True),
        _invite("new@x.it", revoked=True),
        _invite("new@x.it", accepted=True),
        _invite("new@x.it", role="admin"),
        _invite("new@x.it", purpose="account_recovery"),
        _invite("other@x.it"),
    ],
    ids=["expired", "revoked", "accepted", "admin", "recovery", "other_email"],
)
def test_unusable_approval_is_refused(approval: AuthInvite) -> None:
    decision = decide(_identity("new@x.it"), _ctx(approval=approval), now=_NOW)
    assert isinstance(decision, Refuse) and decision.code == "not_approved"


def test_link_refusal_codes_unchanged_without_approval() -> None:
    stale = decide(
        _identity("new@x.it"),
        _ctx(invite=_invite("new@x.it", expired=True)),
        now=_NOW,
    )
    assert isinstance(stale, Refuse) and stale.code == "invite_required"
    mismatch = decide(
        _identity("new@x.it"), _ctx(invite=_invite("other@x.it")), now=_NOW
    )
    assert isinstance(mismatch, Refuse) and mismatch.code == "invite_email_mismatch"


def test_unverified_email_refused_before_approval() -> None:
    decision = decide(_identity(None), _ctx(approval=_invite("new@x.it")), now=_NOW)
    assert isinstance(decision, Refuse) and decision.code == "no_verified_email"


# --- rule 6: domain allowlist ----------------------------------------


def test_domain_allowlist_gates_both_paths() -> None:
    ctx_existing = _ctx(user_id_by_email=_USER, allowed_email_domains=("unito.it",))
    assert isinstance(decide(_identity("a@gmail.com"), ctx_existing, now=_NOW), Refuse)

    invite = _invite("a@gmail.com")
    ctx_invite = _ctx(invite=invite, allowed_email_domains=("unito.it",))
    refused = decide(_identity("a@gmail.com"), ctx_invite, now=_NOW)
    assert isinstance(refused, Refuse) and refused.code == "domain_not_allowed"

    ok = decide(
        _identity("a@unito.it"),
        _ctx(user_id_by_email=_USER, allowed_email_domains=("unito.it",)),
        now=_NOW,
    )
    assert ok == LinkToExisting(_USER, "a@unito.it")


def test_empty_allowlist_permits_everything() -> None:
    decision = decide(
        _identity("a@anywhere.tld"), _ctx(user_id_by_email=_USER), now=_NOW
    )
    assert isinstance(decision, LinkToExisting)


def test_refusal_codes_are_url_safe_slugs() -> None:
    # Each becomes /login?error=<code>, so they must stay short and stable.
    codes = {
        "no_verified_email",
        "invite_required",
        "invite_email_mismatch",
        "not_approved",
        "domain_not_allowed",
    }
    for code in codes:
        assert code.replace("_", "").isalnum()
