"""Account-linking rules for OAuth sign-in (21_MULTI_USER.md §4.7).

A **pure** decision function over facts the caller has already gathered — no
I/O, no database, no HTTP — so every branch is table-testable, which matters
because this is where "sign in with Google" either does or does not become
"take over someone else's account".

The rules, in order:

1. **The provider subject id is the primary key of identity, not the email.**
   Emails change; subject ids do not. An already-linked ``(provider,
   provider_account_id)`` logs that user straight in.
2. **Only a verified email may be used.** Google must assert
   ``email_verified``; GitHub must yield a ``primary && verified`` address
   from ``/user/emails``. No verified address ⇒ refuse, never fall back to a
   ``…@users.noreply.github.com`` placeholder.
3. **Same verified email ⇒ same account.** Safe *only* because of rule 2 —
   without it, a provider that let an attacker assert an unverified address
   would hand them the matching account.
4. **Signup is invite-only.** No account ⇒ a live invite for the verified
   email is required: either the one the flow carries (a link) or an
   *approval* — a live member ``invite`` the administrator pre-created for
   that address. No usable invite either way ⇒ refuse. An approval (the
   by-email match) never creates an admin; admin and account-recovery
   invitations still need their link.
5. **The account's email is always the invite's email** (§4.6). A provider
   identity whose verified email differs from the invite's cannot redeem it —
   this is what stops "accept someone else's invitation with my own Google
   account".
6. ``allowed_email_domains``, when configured, gates both paths.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from ghsci.storage.ids import AuthInviteId, AuthUserId
from ghsci.storage.interfaces.identity import AuthInvite, OAuthProvider


@dataclass(frozen=True)
class ProviderIdentity:
    """What the provider told us, after verification (§4.7 rule 2).

    ``email_normalized`` is ``None`` when the provider yielded no *verified*
    address — the caller must not substitute an unverified one.
    """

    provider: OAuthProvider
    provider_account_id: str
    email_normalized: str | None
    display_name: str | None = None


@dataclass(frozen=True)
class LinkContext:
    """Facts the caller looked up before deciding."""

    #: The user already linked to this (provider, subject id), if any.
    linked_user_id: AuthUserId | None
    #: The user holding this verified email, if any.
    user_id_by_email: AuthUserId | None
    #: A live (unaccepted, unrevoked, unexpired) invite carried by the flow.
    invite: AuthInvite | None
    #: The live member invitation held for the verified email, if any (looked
    #: up by address, not carried by the flow). Used when no link applies.
    approval: AuthInvite | None = None
    #: Empty ⇒ no restriction.
    allowed_email_domains: tuple[str, ...] = ()


# --- outcomes --------------------------------------------------------


@dataclass(frozen=True)
class LoginExisting:
    """Already linked — just issue a session."""

    user_id: AuthUserId


@dataclass(frozen=True)
class LinkToExisting:
    """Same verified email as an existing account: link this provider to it."""

    user_id: AuthUserId
    email_normalized: str


@dataclass(frozen=True)
class CreateFromInvite:
    """Invite-only signup: create the account and redeem the invite together."""

    invite_id: AuthInviteId
    email_normalized: str
    #: True when redeemed by address match, not via a link the user followed.
    via_approval: bool = False


@dataclass(frozen=True)
class Refuse:
    """Terminal failure. ``code`` becomes the ``/login?error=<code>`` slug, so
    it must stay short, stable and free of anything user-specific."""

    code: str
    message: str


Decision = LoginExisting | LinkToExisting | CreateFromInvite | Refuse


def domain_allowed(email_normalized: str, allowed: Sequence[str]) -> bool:
    """Rule 6, shared with the admin invite surface.

    Public and shared deliberately: invite creation and OAuth sign-in are two
    doors into the same deployment, and two copies of this is one of them
    quietly gaining (or losing) a rule the other does not have.
    """

    if not allowed:
        return True
    return email_normalized.rsplit("@", 1)[-1] in allowed


def _invite_is_live(invite: AuthInvite, now: datetime) -> bool:
    # Deliberately does NOT test `rotated_at`. This runs before redemption and
    # has no flow timestamp to compare against; adding one here would also
    # break the password path, which resolves by token hash and is already safe
    # by construction. The rotation check belongs in `redeem_invite`, which is
    # the call that authorises by id.
    return (
        invite.accepted_at is None
        and invite.revoked_at is None
        and invite.expires_at > now
    )


def _approval_is_usable(approval: AuthInvite, email: str, now: datetime) -> bool:
    # Only ever a plain member invitation: an approval must not mint an admin
    # or redeem an account-recovery invite by address alone.
    return (
        _invite_is_live(approval, now)
        and approval.purpose == "invite"
        and approval.role == "member"
        and approval.email_normalized == email
    )


def decide(
    identity: ProviderIdentity, context: LinkContext, *, now: datetime
) -> Decision:
    """Apply §4.7 to one provider callback. Pure."""

    # 1. Subject id wins. A linked account logs in regardless of what the
    #    provider currently says its email is — emails change, and re-checking
    #    the address here would lock a user out after a rename.
    if context.linked_user_id is not None:
        return LoginExisting(context.linked_user_id)

    # 2. No verified address ⇒ nothing safe to match on.
    if identity.email_normalized is None:
        return Refuse(
            "no_verified_email",
            "This provider has no verified primary email for your account. "
            "Verify one with the provider, or sign in with a password.",
        )
    email = identity.email_normalized

    if not domain_allowed(email, context.allowed_email_domains):
        return Refuse(
            "domain_not_allowed",
            "That email domain is not permitted for this deployment.",
        )

    # 3. Same verified email ⇒ same account (safe only because of rule 2).
    if context.user_id_by_email is not None:
        return LinkToExisting(context.user_id_by_email, email)

    # 4/5. No account: invite-only, and the invite's address is binding.
    invite = context.invite
    if (
        invite is not None
        and _invite_is_live(invite, now)
        and invite.email_normalized == email
    ):
        return CreateFromInvite(invite.id, email)
    approval = context.approval
    if approval is not None and _approval_is_usable(approval, email, now):
        return CreateFromInvite(approval.id, email, via_approval=True)
    if invite is None:
        return Refuse(
            "not_approved",
            "The account you chose isn't approved for this portal. Sign in "
            "again and pick the account with the email address your "
            "invitation was sent to.",
        )
    if not _invite_is_live(invite, now):
        return Refuse(
            "invite_required",
            "There is no account for this address. Ask an administrator for "
            "an invitation.",
        )
    return Refuse(
        "invite_email_mismatch",
        f"This invitation is for {invite.email_normalized}. Sign in with "
        "that account, or accept the invitation with a password.",
    )
