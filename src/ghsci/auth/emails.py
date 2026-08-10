"""One definition of "the same address".

Uniqueness, invite lookup and "do you already have an account" all key off the
normalized form, so they must agree character for character. This was three
copies of ``.strip().lower()`` in three modules; a fourth on the new public
request path is how they start disagreeing.

Deliberately conservative: case and surrounding whitespace only. It does NOT
strip Gmail dots or ``+tag`` suffixes — those are provider-specific policies,
and folding them here would silently merge addresses their owners consider
distinct.
"""

from __future__ import annotations


def normalize_email(value: str) -> str:
    """The comparison form of an address. Validate shape separately (EmailStr)."""

    return value.strip().lower()


__all__ = ["normalize_email"]
