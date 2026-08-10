"""One definition of "the same address", enforced structurally.

`normalize_email` exists because uniqueness, invite lookup, OAuth account
linking and "do you already have an account" all key off the normalized form
and must agree character for character. It was written to replace three
hand-rolled copies — and then two of them stayed, because nothing failed when
they did. This is that failure.

A grep test rather than a behavioural one on purpose: the hazard is not that
today's `.strip().lower()` is wrong, it is that the day someone changes
`normalize_email` the copies silently stop agreeing with it. Only a check that
sees the *shape* catches that.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3] / "src" / "ghsci"

#: Modules that decide who an address belongs to. Elsewhere `.strip().lower()`
#: is a perfectly ordinary string operation.
_IDENTITY_PACKAGES = ("auth", "api")

_HAND_ROLLED = re.compile(r"\.strip\(\)\.lower\(\)")

#: The definition itself, and a checksum comparison that is not an address.
_EXEMPT = {"auth/emails.py", "auth/activate.py", "api/body.py"}


def _identity_sources() -> list[Path]:
    return sorted(
        path
        for package in _IDENTITY_PACKAGES
        for path in (_ROOT / package).rglob("*.py")
        if path.relative_to(_ROOT).as_posix() not in _EXEMPT
    )


@pytest.mark.parametrize("path", _identity_sources(), ids=lambda p: p.name)
def test_addresses_are_normalized_through_the_one_helper(path: Path) -> None:
    offenders = [
        f"{path.relative_to(_ROOT)}:{number}"
        for number, line in enumerate(path.read_text().splitlines(), start=1)
        if _HAND_ROLLED.search(line)
    ]
    assert not offenders, (
        f"hand-rolled email normalization at {', '.join(offenders)} — call "
        "ghsci.auth.emails.normalize_email so account linking and invite "
        "matching cannot drift apart"
    )
