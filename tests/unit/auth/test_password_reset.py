"""The signed reset token: bound to one account, one password, one hour."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from ghsci.auth.password_reset import (
    RESET_TTL,
    mint_reset_token,
    reset_token_is_valid,
    reset_token_user_id,
)
from ghsci.auth.passwords import hmac_value
from ghsci.storage.ids import AuthUserId, new_row_id
from ghsci.storage.interfaces.identity import AuthUser

_NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _sign(value: str) -> str:
    return hmac_value("a-server-secret", value)


def _user(**changes: object) -> AuthUser:
    fields: dict[str, object] = {
        "id": AuthUserId(new_row_id()),
        "email": "ada@example.org",
        "email_normalized": "ada@example.org",
        "email_verified": True,
        "password_hash": "$argon2id$one",
        "role": "member",
        "status": "active",
        "created_at": _NOW,
    }
    return AuthUser.model_validate({**fields, **changes})


def test_a_token_names_and_fits_its_account() -> None:
    user = _user()
    token = mint_reset_token(_sign, user, _NOW)
    assert reset_token_user_id(token) == user.id
    assert reset_token_is_valid(_sign, token, user, _NOW)
    assert not reset_token_is_valid(_sign, token, user, _NOW + RESET_TTL)


def test_changing_the_password_ends_the_token() -> None:
    user = _user()
    token = mint_reset_token(_sign, user, _NOW)
    changed = user.model_copy(update={"password_hash": "$argon2id$two"})
    assert not reset_token_is_valid(_sign, token, changed, _NOW)


def test_another_account_or_secret_refuses_the_token() -> None:
    user = _user()
    token = mint_reset_token(_sign, user, _NOW)
    assert not reset_token_is_valid(_sign, token, _user(), _NOW)
    assert not reset_token_is_valid(
        lambda value: hmac_value("other", value), token, user, _NOW
    )


@pytest.mark.parametrize("bad", ["", "x", "a.b.c", "..", "é.é.é", "\ud800"])
def test_junk_is_refused(bad: str) -> None:
    assert reset_token_user_id(bad) is None
    assert not reset_token_is_valid(_sign, bad, _user(), _NOW)


def test_a_stretched_expiry_is_refused() -> None:
    user = _user()
    uid, expires, signature = mint_reset_token(_sign, user, _NOW).split(".")
    late = _NOW + timedelta(minutes=5)
    for forged in (str(int(expires) + 3600), expires + "0", "9" * 5000, "١٢٣", "-1"):
        assert not reset_token_is_valid(
            _sign, f"{uid}.{forged}.{signature}", user, late
        )
    assert not reset_token_is_valid(_sign, f"{uid}.{expires}.é\ud800", user, late)
