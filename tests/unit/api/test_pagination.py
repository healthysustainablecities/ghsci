"""Tier 2 — cursor encoding round-trip + tamper rejection."""

from __future__ import annotations

import pytest

from ghsci.api.pagination import (
    InvalidCursorError,
    UnsupportedCursorVersionError,
    decode_cursor,
    encode_cursor,
)


@pytest.mark.unit
def test_round_trip_preserves_payload() -> None:
    payload = {"created_at": "2026-05-03T12:00:00Z", "city": "São Paulo"}
    token = encode_cursor(payload)
    assert token.startswith("v1.")
    assert decode_cursor(token) == payload


@pytest.mark.unit
@pytest.mark.parametrize(
    "token",
    [
        "garbage-no-dot",
        # The pre-codec admin format: bare base64url JSON, no version prefix.
        "WyIyMDI2LTA4LTMxVDEyOjMwOjE1KzAwOjAwIiwgInJvdy00MiJd",
        "v1.not_base64!!!",
        "v1.WzEsMl0",  # base64url("[1,2]"): not an object
    ],
)
def test_malformed_cursor_rejected(token: str) -> None:
    with pytest.raises(InvalidCursorError):
        decode_cursor(token)


@pytest.mark.unit
@pytest.mark.parametrize("token", ["v0.eyJ4Ijp9", "v9.e30"])
def test_another_version_is_distinguishable_from_garbage(token: str) -> None:
    with pytest.raises(UnsupportedCursorVersionError):
        decode_cursor(token)
