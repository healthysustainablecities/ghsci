"""Tier 2 — §4.9 TOTP: replay, skew, recovery codes, key-ring rotation."""

from __future__ import annotations

import base64
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyotp
import pytest

from ghsci.auth.totp import TotpKeyRingError, TotpService
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import IdentityRepository
from ghsci.storage.sqlite.auth_store import AuthStore

pytestmark = pytest.mark.unit

_T0 = datetime(2026, 8, 8, 12, 0, 30, tzinfo=UTC)


def _key(version: str, byte: bytes) -> str:
    return f"{version}:{base64.urlsafe_b64encode(byte * 32).decode()}"


_RING_V1 = _key("v1", b"a")
_RING_V2_ACTIVE = f"{_key('v2', b'b')},{_RING_V1}"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[AuthStore]:
    store = AuthStore(tmp_path / "auth.sqlite")
    yield store
    store.close()


def _user(repo: IdentityRepository) -> AuthUserId:
    return repo.create_user(
        user_id=AuthUserId(uuid.uuid4()),
        email="a@x.it",
        email_normalized="a@x.it",
        email_verified=True,
        display_name=None,
        password_hash="h",
        role="admin",
        created_at=_T0,
    ).id


def _code_for(uri: str, at: datetime, *, offset_steps: int = 0) -> str:
    secret = pyotp.parse_uri(uri).secret
    assert secret is not None
    return pyotp.TOTP(secret).at(int(at.timestamp()) + offset_steps * 30)


def test_enroll_confirm_verify_and_replay_rejected(store: AuthStore) -> None:
    service = TotpService(_RING_V1)
    with store.repository() as repo:
        uid = _user(repo)
        material = service.enroll(repo, uid, "a@x.it", now=_T0)
        assert not service.is_confirmed(repo, uid)

        code = _code_for(material.provisioning_uri, _T0)
        assert service.verify_code(repo, uid, code, now=_T0, confirm=True)
        assert service.is_confirmed(repo, uid)

        # §4.9 anti-replay: the SAME code inside its validity window dies —
        # the time step was claimed transactionally.
        assert not service.verify_code(repo, uid, code, now=_T0)

        # The next step verifies.
        later = _T0 + timedelta(seconds=30)
        assert service.verify_code(
            repo, uid, _code_for(material.provisioning_uri, later), now=later
        )


def test_skew_window_is_plus_minus_one_step(store: AuthStore) -> None:
    service = TotpService(_RING_V1)
    with store.repository() as repo:
        uid = _user(repo)
        material = service.enroll(repo, uid, "a@x.it", now=_T0)
        # A code from the PREVIOUS step is accepted (clock skew)...
        assert service.verify_code(
            repo,
            uid,
            _code_for(material.provisioning_uri, _T0, offset_steps=-1),
            now=_T0,
        )
        # ...but two steps out is not.
        assert not service.verify_code(
            repo,
            uid,
            _code_for(material.provisioning_uri, _T0, offset_steps=3),
            now=_T0,
        )


def test_recovery_codes_are_single_use(store: AuthStore) -> None:
    service = TotpService(_RING_V1)
    with store.repository() as repo:
        uid = _user(repo)
        material = service.enroll(repo, uid, "a@x.it", now=_T0)
        code = material.recovery_codes[0]
        assert service.redeem_recovery_code(repo, uid, code, now=_T0)
        assert not service.redeem_recovery_code(repo, uid, code, now=_T0)
        assert service.redeem_recovery_code(
            repo, uid, material.recovery_codes[1], now=_T0
        )


def test_key_ring_rotation_reseals_with_active_key(store: AuthStore) -> None:
    """Decrypt-old / encrypt-new on use (§4.9): a credential sealed under v1
    still verifies when v2 is active, and gets re-sealed as v2."""

    with store.repository() as repo:
        uid = _user(repo)
        material = TotpService(_RING_V1).enroll(repo, uid, "a@x.it", now=_T0)
        assert repo.get_totp_credential(uid) is not None
        assert repo.get_totp_credential(uid).key_version == "v1"  # type: ignore[union-attr]

        rotated = TotpService(_RING_V2_ACTIVE)
        assert rotated.verify_code(
            repo, uid, _code_for(material.provisioning_uri, _T0), now=_T0, confirm=True
        )
        credential = repo.get_totp_credential(uid)
        assert credential is not None and credential.key_version == "v2"

        # Still verifies after the re-seal.
        later = _T0 + timedelta(seconds=60)
        assert rotated.verify_code(
            repo, uid, _code_for(material.provisioning_uri, later), now=later
        )


def test_unknown_key_version_fails_closed(store: AuthStore) -> None:
    with store.repository() as repo:
        uid = _user(repo)
        material = TotpService(_RING_V1).enroll(repo, uid, "a@x.it", now=_T0)
        v2_only = TotpService(_key("v2", b"b"))
        with pytest.raises(TotpKeyRingError, match="unknown key version"):
            v2_only.verify_code(
                repo, uid, _code_for(material.provisioning_uri, _T0), now=_T0
            )


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "no-colon-entry",
        "v1:notbase64!!",
        f"v1:{base64.urlsafe_b64encode(b'short').decode()}",
    ],
)
def test_bad_key_ring_rejected_at_construction(bad: str) -> None:
    with pytest.raises(TotpKeyRingError):
        TotpService(bad)
