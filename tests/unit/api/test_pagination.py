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
    payload = {"created_at": "2026-05-03T12:00:00Z", "id": "abc"}
    token = encode_cursor(payload)
    assert token.startswith("v1.")
    assert decode_cursor(token) == payload


@pytest.mark.unit
def test_payload_with_unicode_round_trips() -> None:
    payload = {"name": "Müller", "city": "São Paulo"}
    assert decode_cursor(encode_cursor(payload)) == payload


@pytest.mark.unit
def test_malformed_cursor_rejected() -> None:
    with pytest.raises(InvalidCursorError):
        decode_cursor("garbage-no-dot")


@pytest.mark.unit
def test_old_version_byte_rejected_with_recovery_code() -> None:
    with pytest.raises(UnsupportedCursorVersionError):
        decode_cursor("v0.eyJ4Ijp9")


@pytest.mark.unit
def test_non_base64_payload_rejected() -> None:
    with pytest.raises(InvalidCursorError):
        decode_cursor("v1.not_base64!!!")


@pytest.mark.unit
def test_non_object_payload_rejected() -> None:
    # base64url("[1,2]") = "WzEsMl0"
    with pytest.raises(InvalidCursorError):
        decode_cursor("v1.WzEsMl0")
