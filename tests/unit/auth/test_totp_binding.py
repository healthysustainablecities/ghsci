"""Tier 2 — second-factor storage (plan SEC-8): a sealed TOTP secret opens
only for its own user, and recovery codes carry 128 bits.

The secret is AES-GCM under the key ring (test_totp.py). Without associated
data, a ciphertext opened for whichever row held it: one copied from another
user's row, or from an old backup, verified that user's codes on this one. With
the user and key version as associated data it opens only where it was sealed.
Ciphertexts written before that are re-sealed at startup
(``TotpService.rewrap_unbound``), after which an unbound one is refused.
"""

from __future__ import annotations

import base64
import secrets
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyotp
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ghsci.auth.passwords import hash_token
from ghsci.auth.totp import TotpService
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import IdentityRepository
from ghsci.storage.sqlite.auth_store import AuthStore

pytestmark = pytest.mark.unit

_T0 = datetime(2026, 8, 8, 12, 0, 30, tzinfo=UTC)
_KEY = b"a" * 32
_RING = f"v1:{base64.urlsafe_b64encode(_KEY).decode()}"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[AuthStore]:
    store = AuthStore(tmp_path / "auth.sqlite")
    yield store
    store.close()


def _user(repo: IdentityRepository, email: str) -> AuthUserId:
    return repo.create_user(
        user_id=AuthUserId(uuid.uuid4()),
        email=email,
        email_normalized=email,
        email_verified=True,
        display_name=None,
        password_hash="h",
        role="admin",
        created_at=_T0,
    ).id


def _code(secret_b32: str, at: datetime) -> str:
    return pyotp.TOTP(secret_b32).at(int(at.timestamp()))


def _secret_of(uri: str) -> str:
    secret = pyotp.parse_uri(uri).secret
    assert secret is not None
    return secret


def _legacy_seal(secret_b32: str) -> bytes:
    """What the service wrote before binding: nonce + AES-GCM, no associated data."""
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(_KEY).encrypt(nonce, secret_b32.encode("ascii"), None)


def test_a_secret_copied_to_another_users_row_does_not_open(store: AuthStore) -> None:
    service = TotpService(_RING)
    with store.repository() as repo:
        attacker = _user(repo, "mallory@x.it")
        admin = _user(repo, "admin@x.it")
        mine = service.enroll(repo, attacker, "mallory@x.it", now=_T0)
        service.enroll(repo, admin, "admin@x.it", now=_T0)
        known = repo.get_totp_credential(attacker)
        assert known is not None
        # A write to the admin's row, nothing else: the attacker's own sealed
        # secret, whose codes they can compute.
        repo.upsert_totp_credential(
            user_id=admin,
            secret_ciphertext=known.secret_ciphertext,
            key_version=known.key_version,
            created_at=_T0,
        )
        stolen = _code(_secret_of(mine.provisioning_uri), _T0)
        assert not service.verify_code(repo, admin, stolen, now=_T0, confirm=True)
        # The attacker's own row still works.
        assert service.verify_code(repo, attacker, stolen, now=_T0, confirm=True)


def test_a_secret_sealed_before_binding_still_verifies_and_is_bound_on_use(
    store: AuthStore,
) -> None:
    service = TotpService(_RING)
    secret = pyotp.random_base32()
    with store.repository() as repo:
        uid = _user(repo, "a@x.it")
        legacy = _legacy_seal(secret)
        repo.upsert_totp_credential(
            user_id=uid, secret_ciphertext=legacy, key_version="v1", created_at=_T0
        )
        assert service.verify_code(repo, uid, _code(secret, _T0), now=_T0, confirm=True)
        bound = repo.get_totp_credential(uid)
        assert bound is not None and bound.secret_ciphertext != legacy
        assert bound.confirmed_at is not None
        assert service.rewrap_unbound(repo) == 0  # nothing left to bind


def test_secrets_sealed_before_binding_are_rebound_at_startup(store: AuthStore) -> None:
    """The administrators enrolled today keep their authenticator, its
    confirmation and its replay guard; only the ciphertext changes."""
    service = TotpService(_RING)
    secret = pyotp.random_base32()
    with store.repository() as repo:
        uid = _user(repo, "a@x.it")
        repo.upsert_totp_credential(
            user_id=uid,
            secret_ciphertext=_legacy_seal(secret),
            key_version="v1",
            created_at=_T0,
        )
        repo.confirm_totp(uid, _T0)
        step = int(_T0.timestamp()) // 30
        assert repo.claim_totp_time_step(uid, step)
        before = repo.get_totp_credential(uid)
        assert before is not None

        assert service.rewrap_unbound(repo) == 1
        after = repo.get_totp_credential(uid)
        assert after is not None
        assert after.secret_ciphertext != before.secret_ciphertext
        assert after.key_version == "v1"
        assert after.confirmed_at == before.confirmed_at
        assert after.last_used_time_step == before.last_used_time_step == step

        # The claimed step is still a replay; the next one verifies.
        assert not service.verify_code(repo, uid, _code(secret, _T0), now=_T0)
        later = _T0 + timedelta(seconds=30)
        assert service.verify_code(repo, uid, _code(secret, later), now=later)
        # A second start finds nothing left to bind.
        assert service.rewrap_unbound(repo) == 0


def test_after_startup_an_unbound_secret_is_refused(store: AuthStore) -> None:
    """An unbound ciphertext from an old backup, written into a row after the
    sweep, no longer opens: it could be anyone's."""
    service = TotpService(_RING)
    secret = pyotp.random_base32()
    with store.repository() as repo:
        uid = _user(repo, "a@x.it")
        service.enroll(repo, uid, "a@x.it", now=_T0)
        service.rewrap_unbound(repo)
        repo.upsert_totp_credential(
            user_id=uid,
            secret_ciphertext=_legacy_seal(secret),
            key_version="v1",
            created_at=_T0,
        )
        assert not service.verify_code(
            repo, uid, _code(secret, _T0), now=_T0, confirm=True
        )


def test_recovery_codes_carry_128_bits(store: AuthStore) -> None:
    service = TotpService(_RING)
    with store.repository() as repo:
        uid = _user(repo, "a@x.it")
        codes = service.enroll(repo, uid, "a@x.it", now=_T0).recovery_codes
    assert len(set(codes)) == len(codes) == 10
    for code in codes:
        digits = code.replace("-", "")
        assert len(digits) == 32 and int(digits, 16) >= 0  # 128 bits of hex
        assert code.count("-") == 7  # read and typed in groups of four


def test_a_recovery_code_is_accepted_however_it_is_typed(store: AuthStore) -> None:
    service = TotpService(_RING)
    with store.repository() as repo:
        uid = _user(repo, "a@x.it")
        codes = service.enroll(repo, uid, "a@x.it", now=_T0).recovery_codes
        assert service.redeem_recovery_code(
            repo, uid, codes[0].replace("-", "").upper(), now=_T0
        )
        assert service.redeem_recovery_code(
            repo, uid, " " + codes[1].replace("-", " ") + " ", now=_T0
        )
        assert not service.redeem_recovery_code(repo, uid, codes[0], now=_T0)


def test_recovery_codes_issued_before_still_redeem(store: AuthStore) -> None:
    """The 16-digit codes administrators printed before this change."""
    service = TotpService(_RING)
    old = secrets.token_hex(8)
    with store.repository() as repo:
        uid = _user(repo, "a@x.it")
        repo.replace_recovery_codes(uid, [("r1", hash_token(old))], created_at=_T0)
        assert service.redeem_recovery_code(repo, uid, old, now=_T0)
