"""Admin list cursors ride the shared versioned codec (api.pagination).

The admin lists used to carry a second, unversioned base64 dialect — which
forfeited the rotation property the shared codec exists for (bump the version,
stale tokens 400 into a clean first-page reset instead of being misread).
These pin the wrapper's contract over the shared codec.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from ghsci.api.pagination import (
    CURSOR_VERSION,
    InvalidCursorError,
)
from ghsci.api.routes.admin._shared import decode_cursor, encode_cursor

pytestmark = pytest.mark.unit

_WHEN = datetime(2026, 8, 31, 12, 30, 15, tzinfo=UTC)


def test_round_trip_preserves_timestamp_and_tiebreak_id() -> None:
    token = encode_cursor(_WHEN, "row-42")
    assert token.startswith(f"{CURSOR_VERSION}.")
    assert decode_cursor(token) == (_WHEN, "row-42")


def test_absent_cursor_means_first_page() -> None:
    assert decode_cursor(None) is None
    assert decode_cursor("") is None


def test_a_versioned_token_with_wrong_payload_shape_is_unreadable() -> None:
    from ghsci.api.pagination import encode_cursor as encode_payload

    with pytest.raises(InvalidCursorError):
        decode_cursor(encode_payload({"unexpected": "shape"}))
