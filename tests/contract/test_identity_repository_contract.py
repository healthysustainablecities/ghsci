"""Tier 3 — the ``IdentityRepository`` contract, written against the Protocol.

Only SQLite implements the port today, so this is deliberately **not**
parameterized over ``CONTROL_PLANE_BACKENDS`` — but every assertion goes
through the ``IdentityRepository`` Protocol type, so a future second adapter
inherits the suite by joining the fixture, changing nothing else.

The behaviours pinned here are the ones the spec calls contracts rather
than implementation detail: single-winner conditional transitions, the
last-admin guard, revoke-and-replace for expired invites, cascade shapes,
and DTO immutability.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from pydantic import BaseModel, ValidationError

from ghsci.storage.ids import AuthInviteId, AuthUserId
from ghsci.storage.interfaces import identity
from ghsci.storage.interfaces.identity import (
    AccessRequest,
    AuthSession,
    DuplicateAccessTokenError,
    DuplicatePendingInviteError,
    DuplicateUserError,
    IdentityRepository,
    InviteNotLiveError,
    LastActiveAdminError,
    PersonalAccessToken,
    TooManyAccessTokensError,
    UnknownInviteError,
    UnknownUserError,
    UserDeletingError,
    UserDeletionOperation,
    delivery_state_from_row,
)
from tests._support.identity import auth_store

pytestmark = pytest.mark.contract

_T0 = datetime(2026, 8, 8, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[IdentityRepository]:
    with auth_store(tmp_path) as store:
        with store.repository() as repository:
            yield repository


def _user(repo: IdentityRepository, email: str, *, role: str = "member") -> AuthUserId:
    return repo.create_user(
        user_id=AuthUserId(uuid.uuid4()),
        email=email,
        email_normalized=email,
        email_verified=True,
        display_name=None,
        password_hash="h",
        role=role,  # type: ignore[arg-type]
        created_at=_T0,
    ).id


def _invite(
    repo: IdentityRepository,
    email: str,
    token_hash: str,
    *,
    created_at: datetime = _T0,
    expires_at: datetime | None = None,
) -> AuthInviteId:
    invite_id = AuthInviteId(uuid.uuid4())
    repo.create_invite(
        invite_id=invite_id,
        email_normalized=email,
        token_hash=token_hash,
        role="member",
        purpose="invite",
        invited_by=None,
        created_at=created_at,
        expires_at=expires_at or (_T0 + timedelta(days=7)),
    )
    return invite_id


def _rotate(
    repo: IdentityRepository,
    invite_id: AuthInviteId,
    *,
    expected: int = 0,
    at: datetime = _T0,
) -> None:
    repo.rotate_invite_token(
        invite_id,
        token_hash=f"rotated-{expected}-{at.isoformat()}",
        expires_at=at + timedelta(days=7),
        at=at,
        expected_rotation_count=expected,
    )


def _access_request(email: str) -> AccessRequest:
    return AccessRequest(
        id=str(uuid.uuid4()),
        email=email,
        email_normalized=email,
        created_at=_T0,
    )


def test_dtos_are_frozen_and_closed() -> None:
    dtos = [
        model
        for model in vars(identity).values()
        if isinstance(model, type)
        and issubclass(model, BaseModel)
        and model.__module__ == identity.__name__
    ]
    assert dtos
    for model in dtos:
        assert model.model_config.get("frozen") is True, model
        assert model.model_config.get("extra") == "forbid", model


def test_duplicate_email_is_a_typed_error(repo: IdentityRepository) -> None:
    _user(repo, "a@x.it")
    with pytest.raises(DuplicateUserError):
        _user(repo, "a@x.it")


def test_last_admin_guard_on_demote_disable(
    repo: IdentityRepository,
) -> None:
    admin = _user(repo, "admin@x.it", role="admin")
    for attempt in (
        lambda: repo.set_role(admin, "member"),
        lambda: repo.set_status(admin, "disabled"),
    ):
        with pytest.raises(LastActiveAdminError):
            attempt()
    # A second active admin releases the guard.
    repo.set_role(_user(repo, "second@x.it"), "admin")
    repo.set_role(admin, "member")


def test_expired_pending_invite_is_replaced_not_stuck(
    repo: IdentityRepository,
) -> None:
    _invite(
        repo,
        "b@x.it",
        "t-old",
        created_at=_T0 - timedelta(days=9),
        expires_at=_T0 - timedelta(days=2),
    )
    # Same address again while the old one is expired-but-pending: succeeds,
    # revoking the stale row in the same transaction (§4.5).
    _invite(repo, "b@x.it", "t-new", created_at=_T0)
    # A LIVE pending invite still blocks.
    with pytest.raises(DuplicatePendingInviteError):
        _invite(repo, "b@x.it", "t-third", created_at=_T0)


def test_redeem_invite_has_one_winner(repo: IdentityRepository) -> None:
    user = _user(repo, "c@x.it")
    invite = _invite(repo, "d@x.it", "t-1")
    assert repo.redeem_invite(invite, accepted_user_id=user, at=_T0) is True
    assert repo.redeem_invite(invite, accepted_user_id=user, at=_T0) is False


# --- resend: rotation, delivery, retention ---------------------------


def test_rotation_replaces_the_credential_and_resets_delivery(
    repo: IdentityRepository,
) -> None:
    """What "resend" is. The raw token is unrecoverable — only its hash is
    stored — so the same link cannot be sent twice; a new one is minted on the
    same row, keeping the id that ``auth_access_request`` points at and the
    ``created_at`` the keyset cursor depends on."""

    invite = _invite(repo, "r@x.it", "t-old")
    repo.begin_invite_delivery(invite, at=_T0)
    repo.record_invite_delivery(
        invite, state="relay_failed", error="timeout", expected_rotation_count=0
    )

    repo.rotate_invite_token(
        invite,
        token_hash="t-new",
        expires_at=_T0 + timedelta(days=14),
        at=_T0 + timedelta(hours=1),
        expected_rotation_count=0,
    )

    assert repo.get_invite_by_token_hash("t-old") is None
    assert repo.get_invite_by_token_hash("t-new") is not None
    after = repo.get_invite(invite)
    assert after.rotation_count == 1
    assert after.rotated_at == _T0 + timedelta(hours=1)
    assert after.expires_at == _T0 + timedelta(days=14)
    assert after.created_at == _T0, "the keyset cursor must not move"
    # The whole per-token delivery block resets together, or `NULL` stops
    # meaning "nothing attempted for THIS token".
    assert after.delivery_state == "unknown"
    assert after.delivery_error is None
    assert after.delivery_last_attempt_at is None


def test_rotation_destroys_the_flows_that_carry_the_old_invite_id(
    repo: IdentityRepository,
) -> None:
    """Both credentials that authorise by id, dropped together. They close the
    *pre-exchange* window cheaply — they are not the guarantee, which is why
    ``redeem_invite`` also checks ``rotated_at``."""

    from ghsci.storage.interfaces.identity import InviteFlow, OAuthTransaction

    invite = _invite(repo, "kill@x.it", "t-k")
    repo.create_invite_flow(
        InviteFlow(
            id="flow-r",
            invite_id=invite,
            flow_hmac="hm",
            created_at=_T0,
            expires_at=_T0 + timedelta(minutes=10),
        )
    )
    repo.create_oauth_transaction(
        OAuthTransaction(
            state_hash="sh-r",
            provider="google",
            browser_binding_hmac="bb",
            pkce_verifier="pk",
            oidc_nonce="no",
            invite_id=invite,
            next_path=None,
            created_at=_T0,
            expires_at=_T0 + timedelta(minutes=10),
        )
    )

    _rotate(repo, invite)

    assert repo.consume_invite_flow("flow-r", now=_T0) is None
    assert repo.consume_oauth_transaction("sh-r", now=_T0) is None


def test_rotation_says_why_it_refused(repo: IdentityRepository) -> None:
    """Four outcomes, because the route renders a different sentence for each.

    ``superseded`` is the compare-and-swap loser: without it two concurrent
    resends both report success, only the last-committed token works, and the
    first administrator walks away holding a dead URL.
    """

    absent = AuthInviteId(uuid.uuid4())
    with pytest.raises(UnknownInviteError):
        _rotate(repo, absent)

    stale = _invite(repo, "cas@x.it", "t-cas")
    _rotate(repo, stale, expected=0)
    with pytest.raises(InviteNotLiveError) as superseded:
        _rotate(repo, stale, expected=0)  # the value the loser read
    assert superseded.value.state == "superseded"

    revoked = _invite(repo, "rev@x.it", "t-rev")
    repo.revoke_invite(revoked, _T0)
    with pytest.raises(InviteNotLiveError) as gone:
        _rotate(repo, revoked)
    assert gone.value.state == "revoked"

    accepted = _invite(repo, "acc@x.it", "t-acc")
    repo.redeem_invite(accepted, accepted_user_id=_user(repo, "u@x.it"), at=_T0)
    with pytest.raises(InviteNotLiveError) as spent:
        _rotate(repo, accepted)
    assert spent.value.state == "accepted"


def test_rotation_does_not_care_that_the_invite_expired(
    repo: IdentityRepository,
) -> None:
    """Resending an expired invitation is the point. The lifetime cap is a
    route decision — the repository has no settings to enforce it with."""

    invite = _invite(repo, "old@x.it", "t-x", expires_at=_T0 - timedelta(days=1))
    _rotate(repo, invite)
    assert repo.get_invite(invite).rotation_count == 1


def test_redemption_is_bound_to_the_token_generation_the_flow_began_with(
    repo: IdentityRepository,
) -> None:
    """The OAuth acceptance path authorises BY ID, and rotation leaves the id
    intact. Deleting the flow rows does not cover it: the transaction row is
    consumed and committed *before* the provider round trip, so mid-exchange
    the invite id lives only in a Python variable — this predicate is what
    stops a superseded link creating an account."""

    invite = _invite(repo, "flow@x.it", "t-flow")
    user = _user(repo, "flowuser@x.it")
    started = _T0
    _rotate(repo, invite, at=started + timedelta(seconds=1))

    assert (
        repo.redeem_invite(
            invite, accepted_user_id=user, at=_T0, flow_started_at=started
        )
        is False
    )
    # A flow begun AFTER the rotation holds the current token, so it wins.
    assert (
        repo.redeem_invite(
            invite,
            accepted_user_id=user,
            at=_T0,
            flow_started_at=started + timedelta(seconds=2),
        )
        is True
    )


def test_the_password_path_redeems_a_rotated_invite_without_a_flow(
    repo: IdentityRepository,
) -> None:
    """``flow_started_at=None`` means "no flow to bind to; resolving by token
    hash IS the binding" — not "now". That path re-resolves inside its own
    transaction, so rotation has already killed the old link for it."""

    invite = _invite(repo, "pw@x.it", "t-pw")
    _rotate(repo, invite)
    assert (
        repo.redeem_invite(invite, accepted_user_id=_user(repo, "pwu@x.it"), at=_T0)
        is True
    )


def test_delivery_is_stamped_before_and_after_the_send(
    repo: IdentityRepository,
) -> None:
    """Two writes, so that ``unknown`` can mean something. With
    ``delivery_last_attempt_at`` set it reads "in flight, outcome unrecorded";
    NULL reads "nothing attempted for this token". Recorded only afterwards,
    those two are indistinguishable."""

    invite = _invite(repo, "d1@x.it", "t-d1")
    fresh = repo.get_invite(invite)
    assert fresh.delivery_state == "unknown"
    assert fresh.delivery_last_attempt_at is None

    count = repo.begin_invite_delivery(invite, at=_T0)
    assert count == 0
    in_flight = repo.get_invite(invite)
    assert in_flight.delivery_state == "unknown"
    assert in_flight.delivery_last_attempt_at == _T0

    repo.record_invite_delivery(
        invite, state="relay_sent", error=None, expected_rotation_count=count
    )
    assert repo.get_invite(invite).delivery_state == "relay_sent"

    assert repo.begin_invite_delivery(AuthInviteId(uuid.uuid4()), at=_T0) is None


def test_a_row_written_before_the_rename_reads_back_in_the_new_vocabulary(
    repo: IdentityRepository,
) -> None:
    """`sent`/`failed` rows predate the relay-named states and no migration may
    rewrite them: `UPDATE ... SET` is forbidden in the identity series, because
    `auth.sqlite` outlives every data reset. So the mapping happens on READ, and
    this is the only test that can catch it going missing."""

    assert delivery_state_from_row("sent") == "relay_sent"
    assert delivery_state_from_row("failed") == "relay_failed"
    # Current spellings survive a round trip unchanged...
    for state in ("unknown", "manual", "relay_sent", "relay_failed"):
        assert delivery_state_from_row(state) == state
    # ...and anything else reads as "we don't know", which is what it is. The
    # column carries no CHECK, deliberately, so this case is reachable.
    assert delivery_state_from_row("something_else") == "unknown"

    invite = _invite(repo, "legacy@x.it", "t-legacy")
    count = repo.begin_invite_delivery(invite, at=_T0)
    repo.record_invite_delivery(
        invite, state="relay_sent", error=None, expected_rotation_count=count
    )
    assert repo.get_invite(invite).delivery_state == "relay_sent"


def test_a_slow_delivery_cannot_overwrite_a_newer_one(
    repo: IdentityRepository,
) -> None:
    """A begins and hangs; B rotates and reports `sent`; A's late stamp must
    miss. Silent, not an error — the mail either went or did not, and the
    bookkeeping must never fail the request that created the invite."""

    invite = _invite(repo, "d2@x.it", "t-d2")
    stale = repo.begin_invite_delivery(invite, at=_T0)
    assert stale is not None
    _rotate(repo, invite, expected=stale)
    fresh = repo.begin_invite_delivery(invite, at=_T0)
    repo.record_invite_delivery(
        invite, state="relay_sent", error=None, expected_rotation_count=fresh or 0
    )

    repo.record_invite_delivery(
        invite, state="relay_failed", error="timeout", expected_rotation_count=stale
    )

    current = repo.get_invite(invite)
    assert current.delivery_state == "relay_sent"
    assert current.delivery_error is None


def test_sweep_collects_expired_invites_but_keeps_accepted_ones(
    repo: IdentityRepository,
) -> None:
    """An accepted row is the record of who vouched for whom, and it outlives
    the credential. An unanswered one past its expiry is litter."""

    _invite(repo, "gone@x.it", "t-g", expires_at=_T0 - timedelta(days=1))
    kept_live = _invite(repo, "live@x.it", "t-l")
    accepted = _invite(repo, "yes@x.it", "t-y", expires_at=_T0 - timedelta(days=1))
    repo.redeem_invite(
        accepted, accepted_user_id=_user(repo, "yesu@x.it"), at=_T0 - timedelta(days=2)
    )

    assert repo.sweep_invites(expired_before=_T0) == 1
    assert {invite.id for invite in repo.list_invites()} == {kept_live, accepted}


def test_consumables_have_one_winner(repo: IdentityRepository) -> None:
    from ghsci.storage.interfaces.identity import InviteFlow, OAuthTransaction

    invite = _invite(repo, "e@x.it", "t-2")
    repo.create_invite_flow(
        InviteFlow(
            id="flow-1",
            invite_id=invite,
            flow_hmac="hm",
            created_at=_T0,
            expires_at=_T0 + timedelta(minutes=10),
        )
    )
    assert repo.consume_invite_flow("flow-1", now=_T0) is not None
    assert repo.consume_invite_flow("flow-1", now=_T0) is None

    repo.create_oauth_transaction(
        OAuthTransaction(
            state_hash="sh-1",
            provider="google",
            browser_binding_hmac="bb",
            pkce_verifier="pk",
            created_at=_T0,
            expires_at=_T0 + timedelta(minutes=10),
        )
    )
    assert repo.consume_oauth_transaction("sh-1", now=_T0) is not None
    assert repo.consume_oauth_transaction("sh-1", now=_T0) is None
    # Expired ⇒ consuming fails even for a fresh row.
    repo.create_oauth_transaction(
        OAuthTransaction(
            state_hash="sh-2",
            provider="google",
            browser_binding_hmac="bb",
            pkce_verifier="pk",
            created_at=_T0,
            expires_at=_T0 - timedelta(seconds=1),
        )
    )
    assert repo.consume_oauth_transaction("sh-2", now=_T0) is None


def test_access_request_admission_deduplicates_and_caps_atomically(
    repo: IdentityRepository,
) -> None:
    assert (
        repo.admit_access_request(_access_request("a@example.org"), max_pending=2)
        == "stored"
    )
    assert (
        repo.admit_access_request(_access_request("a@example.org"), max_pending=2)
        == "duplicate"
    )
    assert (
        repo.admit_access_request(_access_request("b@example.org"), max_pending=2)
        == "stored"
    )
    assert (
        repo.admit_access_request(_access_request("c@example.org"), max_pending=2)
        == "full"
    )


def test_concurrent_access_requests_have_one_capacity_winner(tmp_path: Path) -> None:
    """Two connections racing for the final slot cannot both insert."""

    with auth_store(tmp_path) as store:
        barrier = Barrier(2)

        def admit(email: str) -> str:
            barrier.wait()
            with store.repository() as repository:
                return repository.admit_access_request(
                    _access_request(email), max_pending=1
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(
                pool.map(admit, ("race-a@example.org", "race-b@example.org"))
            )

    assert sorted(outcomes) == ["full", "stored"]


def test_finalized_deletion_cascades_credentials(repo: IdentityRepository) -> None:
    """Finalizing an account deletion deletes the identity row; its sessions,
    TOTP and recovery codes go with it (``ON DELETE CASCADE``)."""
    admin = _user(repo, "root@x.it", role="admin")
    member = _user(repo, "m@x.it")
    assert admin  # keeps the guard satisfied while deleting the member
    repo.issue_session(
        AuthSession(
            id_hash="H" * 64,
            user_id=member,
            state="active",
            generation=1,
            created_at=_T0,
            last_used_at=_T0,
            expires_at=_T0 + timedelta(days=7),
            absolute_expires_at=_T0 + timedelta(days=30),
        )
    )
    repo.upsert_totp_credential(
        user_id=member, secret_ciphertext=b"ct", key_version="v1", created_at=_T0
    )
    repo.replace_recovery_codes(member, [("r1", "ch1")], created_at=_T0)
    operation = repo.freeze_user_for_deletion(
        UserDeletionOperation(
            id=str(uuid.uuid4()),
            target_user_id=member,
            target_email_hint="m@x.it",
            created_at=_T0,
            updated_at=_T0,
        ),
        [],
        at=_T0,
    )
    assert repo.claim_user_deletion(token="t", boot_id="b", now=_T0) is not None
    assert repo.finalize_user_deletion(operation.id, token="t", at=_T0) is True
    assert repo.resolve_session("H" * 64) is None
    assert repo.get_totp_credential(member) is None
    with pytest.raises(UnknownUserError):
        repo.get_user(member)


def test_generation_is_monotonic(repo: IdentityRepository) -> None:
    assert repo.current_generation() == 1
    assert repo.bump_generation(at=_T0) == 2
    assert repo.bump_generation(at=_T0) == 3
    assert repo.current_generation() == 3


def test_frozen_dto_rejects_mutation(repo: IdentityRepository) -> None:
    user = repo.get_user(_user(repo, "f@x.it"))
    with pytest.raises(ValidationError):
        user.role = "admin"  # type: ignore[misc]


# --- console aggregates -----------------------------------------------


def test_confirmed_totp_user_ids_returns_only_confirmed(
    repo: IdentityRepository,
) -> None:
    """The set form exists so the administration console does not ask per row.

    ``get_totp_credential`` selects ``secret_ciphertext`` to answer a boolean
    about ``confirmed_at``; calling it once per account would pull every TOTP
    secret in the installation into process memory to render a table.
    """

    confirmed = _user(repo, "confirmed@example.org")
    pending = _user(repo, "pending@example.org")
    _user(repo, "none@example.org")

    for user_id in (confirmed, pending):
        repo.upsert_totp_credential(
            user_id=user_id,
            secret_ciphertext=b"x",
            key_version="v1",
            created_at=_T0,
        )
    repo.confirm_totp(confirmed, at=_T0)

    assert repo.confirmed_totp_user_ids() == {confirmed}


def test_deletion_stages_tells_stuck_from_in_progress(
    repo: IdentityRepository,
) -> None:
    """The stage, not a boolean.

    ``is_user_deleting`` tests ``stage <> 'done'`` because it is the
    fail-closed freeze predicate — it counts a FAILED deletion as one still
    running. A console that inherited that would hide the single account
    needing an administrator to resume the operation.
    """

    running = _user(repo, "running@example.org")
    stuck = _user(repo, "stuck@example.org")
    _user(repo, "untouched@example.org")

    operations = {}
    for user_id, email in (
        (running, "running@example.org"),
        (stuck, "stuck@example.org"),
    ):
        operations[user_id] = str(uuid.uuid4())
        repo.freeze_user_for_deletion(
            UserDeletionOperation(
                id=operations[user_id],
                target_user_id=user_id,
                target_email_hint=email,
                created_at=_T0,
                updated_at=_T0,
            ),
            [],
            at=_T0,
        )
    repo.record_user_deletion_failure(
        operations[stuck],
        category="terminal",
        message="manual repair required",
        next_attempt_at=None,
        at=_T0,
    )

    stages = repo.deletion_stages()

    assert stages[stuck] == "failed"
    assert stages[running] != "failed"
    assert repo.is_user_deleting(stuck), (
        "still frozen — the freeze predicate is coarser"
    )


def test_the_app_language_is_saved_and_cleared(repo: IdentityRepository) -> None:
    user_id = _user(repo, "lang@x.it")
    assert repo.get_user(user_id).ui_language is None  # follows the browser
    assert repo.set_ui_language(user_id, "es").ui_language == "es"
    assert repo.get_user(user_id).ui_language == "es"
    assert repo.set_ui_language(user_id, None).ui_language is None
    with pytest.raises(UnknownUserError):
        repo.set_ui_language(AuthUserId(uuid.uuid4()), "es")


# --- personal access tokens (§4.10) -----------------------------------


def _access_token(
    user_id: AuthUserId,
    public_id: str = "pub000000001",
    *,
    created_at: datetime = _T0,
    expires_at: datetime | None = None,
) -> PersonalAccessToken:
    return PersonalAccessToken(
        id=str(uuid.uuid4()),
        public_id=public_id,
        user_id=user_id,
        name="notebook",
        scopes=("projects:read",),
        generation=1,
        created_at=created_at,
        expires_at=expires_at or (created_at + timedelta(days=90)),
    )


def test_an_access_token_resolves_by_its_public_id_alone(
    repo: IdentityRepository,
) -> None:
    """One indexed read: the public id locates the row, its owner comes with
    it, and the MAC is returned for the caller to compare in constant time."""

    member = _user(repo, "pat@x.it")
    token = _access_token(member)
    repo.create_access_token(token, secret_hmac="m" * 64, max_live=50)

    found = repo.resolve_access_token(token.public_id)
    assert found is not None
    resolved, secret_hmac, user = found
    assert resolved == token
    assert secret_hmac == "m" * 64
    assert user.id == member
    assert repo.resolve_access_token("pub000000002") is None
    # The listing is metadata: the MAC never leaves the store through it.
    listed = repo.list_access_tokens(member)
    assert listed == [token]
    assert "m" * 64 not in repr(listed)


def test_a_public_id_names_one_token(repo: IdentityRepository) -> None:
    member = _user(repo, "pat@x.it")
    repo.create_access_token(_access_token(member), secret_hmac="a", max_live=50)
    with pytest.raises(DuplicateAccessTokenError):
        repo.create_access_token(_access_token(member), secret_hmac="b", max_live=50)


def test_revoking_an_access_token_has_one_winner_and_one_owner(
    repo: IdentityRepository,
) -> None:
    owner = _user(repo, "owner@x.it")
    other = _user(repo, "other@x.it")
    token = _access_token(owner)
    repo.create_access_token(token, secret_hmac="m", max_live=50)

    assert repo.revoke_access_token(other, token.id, at=_T0) is False
    assert repo.revoke_access_token(owner, token.id, at=_T0) is True
    assert repo.revoke_access_token(owner, token.id, at=_T0) is False
    # Gone from the list; still resolvable, so a refusal can say why.
    assert repo.list_access_tokens(owner) == []
    # And still the account's data until the sweep: the export lists it.
    (revoked,) = repo.list_access_tokens(owner, include_revoked=True)
    assert revoked.id == token.id and revoked.revoked_at == _T0
    found = repo.resolve_access_token(token.public_id)
    assert found is not None and found[0].revoked_at == _T0


def test_the_live_token_cap_counts_only_live_tokens(
    repo: IdentityRepository,
) -> None:
    """Checked inside the inserting transaction, at the new token's creation
    instant: an expired or revoked token holds no place."""

    member = _user(repo, "cap@x.it")
    repo.create_access_token(
        _access_token(
            member,
            "pub000000001",
            created_at=_T0 - timedelta(days=10),
            expires_at=_T0 - timedelta(days=1),
        ),
        secret_hmac="1",
        max_live=2,
    )
    second = _access_token(member, "pub000000002")
    repo.create_access_token(second, secret_hmac="2", max_live=2)
    repo.create_access_token(
        _access_token(member, "pub000000003"), secret_hmac="3", max_live=2
    )
    with pytest.raises(TooManyAccessTokensError):
        repo.create_access_token(
            _access_token(member, "pub000000004"), secret_hmac="4", max_live=2
        )
    repo.revoke_access_token(member, second.id, at=_T0)
    repo.create_access_token(
        _access_token(member, "pub000000004"), secret_hmac="4", max_live=2
    )


def test_last_use_is_a_conditional_write(repo: IdentityRepository) -> None:
    """A busy script must not write on every request: the stamp moves only
    when the stored one is older than the caller's threshold."""

    member = _user(repo, "busy@x.it")
    token = _access_token(member)
    repo.create_access_token(token, secret_hmac="m", max_live=50)
    assert repo.touch_access_token(token.id, at=_T0, stale_before=_T0) is True
    soon = _T0 + timedelta(minutes=1)
    assert (
        repo.touch_access_token(
            token.id, at=soon, stale_before=soon - timedelta(minutes=15)
        )
        is False
    )
    found = repo.resolve_access_token(token.public_id)
    assert found is not None and found[0].last_used_at == _T0


def test_disabling_and_freezing_end_every_access_token(
    repo: IdentityRepository,
) -> None:
    member = _user(repo, "end@x.it")
    for public_id in ("pub000000001", "pub000000002"):
        repo.create_access_token(
            _access_token(member, public_id), secret_hmac=public_id, max_live=50
        )
    assert repo.revoke_access_tokens_for_user(member, at=_T0) == 2
    assert repo.revoke_access_tokens_for_user(member, at=_T0) == 0

    frozen = _user(repo, "frozen@x.it")
    repo.create_access_token(
        _access_token(frozen, "pub000000003"), secret_hmac="3", max_live=50
    )
    repo.freeze_user_for_deletion(
        UserDeletionOperation(
            id=str(uuid.uuid4()),
            target_user_id=frozen,
            target_email_hint="frozen@x.it",
            created_at=_T0,
            updated_at=_T0,
        ),
        [],
        at=_T0,
    )
    found = repo.resolve_access_token("pub000000003")
    assert found is not None and found[0].revoked_at == _T0
    # And no new one is minted for an account being deleted.
    with pytest.raises(UserDeletingError):
        repo.create_access_token(
            _access_token(frozen, "pub000000004"), secret_hmac="4", max_live=50
        )


def test_finalized_deletion_cascades_access_tokens(repo: IdentityRepository) -> None:
    _user(repo, "root@x.it", role="admin")
    member = _user(repo, "gone@x.it")
    repo.create_access_token(_access_token(member), secret_hmac="m", max_live=50)
    operation = repo.freeze_user_for_deletion(
        UserDeletionOperation(
            id=str(uuid.uuid4()),
            target_user_id=member,
            target_email_hint="gone@x.it",
            created_at=_T0,
            updated_at=_T0,
        ),
        [],
        at=_T0,
    )
    assert repo.claim_user_deletion(token="t", boot_id="b", now=_T0) is not None
    assert repo.finalize_user_deletion(operation.id, token="t", at=_T0) is True
    assert repo.resolve_access_token("pub000000001") is None


def test_the_sweep_drops_long_ended_access_tokens_only(
    repo: IdentityRepository,
) -> None:
    member = _user(repo, "sweep@x.it")
    live = _access_token(member, "pub000000001")
    old_expired = _access_token(
        member,
        "pub000000002",
        created_at=_T0 - timedelta(days=100),
        expires_at=_T0 - timedelta(days=40),
    )
    recent_expired = _access_token(
        member,
        "pub000000003",
        created_at=_T0 - timedelta(days=100),
        expires_at=_T0 - timedelta(days=1),
    )
    old_revoked = _access_token(member, "pub000000004")
    for token in (live, old_expired, recent_expired, old_revoked):
        repo.create_access_token(token, secret_hmac=token.public_id, max_live=50)
    repo.revoke_access_token(member, old_revoked.id, at=_T0 - timedelta(days=40))

    assert repo.sweep_access_tokens(ended_before=_T0 - timedelta(days=30)) == 2
    assert repo.resolve_access_token(live.public_id) is not None
    assert repo.resolve_access_token(recent_expired.public_id) is not None
    assert repo.resolve_access_token(old_expired.public_id) is None
    assert repo.resolve_access_token(old_revoked.public_id) is None


# --- what an account can download about itself (SEC-6) ---------------


def _session(user_id: AuthUserId, id_hash: str, *, at: datetime) -> AuthSession:
    return AuthSession(
        id_hash=id_hash,
        user_id=user_id,
        state="active",
        generation=1,
        created_at=at,
        last_used_at=at,
        expires_at=at + timedelta(days=7),
        absolute_expires_at=at + timedelta(days=30),
        ip_hash="ip-hmac",
        user_agent_hash="ua-hmac",
    )


def test_a_users_sessions_are_listed_newest_first_and_only_theirs(
    repo: IdentityRepository,
) -> None:
    mine = _user(repo, "mine@x.it")
    other = _user(repo, "other@x.it")
    repo.issue_session(_session(mine, "A" * 64, at=_T0))
    repo.issue_session(_session(mine, "B" * 64, at=_T0 + timedelta(hours=1)))
    repo.issue_session(_session(other, "C" * 64, at=_T0))
    repo.revoke_session("A" * 64, _T0 + timedelta(hours=2))

    sessions = repo.list_sessions_for_user(mine)

    # Revoked rows are listed too: until the sweep removes them they are data
    # the store holds about this person.
    assert [s.id_hash for s in sessions] == ["B" * 64, "A" * 64]
    assert sessions[1].revoked_at == _T0 + timedelta(hours=2)


def test_invites_are_listed_by_who_sent_them_and_by_who_received_them(
    repo: IdentityRepository,
) -> None:
    admin = _user(repo, "admin@x.it", role="admin")
    # An older invitation to the same address, from nobody, long expired — so
    # the one below replaces it rather than colliding with it.
    _invite(
        repo,
        "a@x.it",
        "t-unrelated",
        created_at=_T0 - timedelta(days=30),
        expires_at=_T0 - timedelta(days=23),
    )
    for n, email in enumerate(("a@x.it", "b@x.it")):
        repo.create_invite(
            invite_id=AuthInviteId(uuid.uuid4()),
            email_normalized=email,
            token_hash=f"t-{email}",
            role="member",
            purpose="invite",
            invited_by=admin,
            created_at=_T0 + timedelta(minutes=n),
            expires_at=_T0 + timedelta(days=7),
        )
    sent = repo.list_invites_issued_by(admin)
    received = repo.list_invites_for_email("a@x.it")

    assert [i.email_normalized for i in sent] == ["b@x.it", "a@x.it"]
    assert [i.invited_by for i in received] == [admin, None]


def test_access_requests_are_listed_for_one_address(
    repo: IdentityRepository,
) -> None:
    repo.admit_access_request(_access_request("asker@x.it"), max_pending=10)
    repo.admit_access_request(_access_request("someone@x.it"), max_pending=10)

    rows = repo.list_access_requests_for_email("asker@x.it")

    assert [r.email_normalized for r in rows] == ["asker@x.it"]


def test_unused_recovery_codes_are_counted_never_returned(
    repo: IdentityRepository,
) -> None:
    user = _user(repo, "codes@x.it")
    assert repo.count_unused_recovery_codes(user) == 0
    repo.replace_recovery_codes(
        user, [("r1", "h1"), ("r2", "h2"), ("r3", "h3")], created_at=_T0
    )
    repo.redeem_recovery_code(user, "h2", _T0)
    assert repo.count_unused_recovery_codes(user) == 2
