"""Tier 5 — no e2e module may disable itself wholesale.

A module-level `pytestmark = pytest.mark.skip` is how a hundred Tier-5 tests
went dark at once and stayed that way: the suite still reported green, the
skipped count was the only signal, and tests that had nothing to do with the
reason for the skip went with them.

Per-test skips stay legal — a case genuinely waiting on something absent should
say so, next to itself, where the next person to read it will see it. What is
refused here is the blanket form, which hides how many tests it took down and
why each of them qualified.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e

# `pytestmark = pytest.mark.skip(...)` and the list form, at module level only —
# an indented occurrence is inside a class or function and is not blanket.
_BLANKET = re.compile(r"^pytestmark\s*=.*\bskip\b", re.MULTILINE)


def test_no_e2e_module_is_skipped_wholesale() -> None:
    offenders = sorted(
        path.name
        for path in Path(__file__).parent.glob("*.py")
        if _BLANKET.search(path.read_text())
    )

    assert not offenders, (
        "these modules skip themselves entirely: "
        + ", ".join(offenders)
        + ". Skip the individual tests that are blocked, each with its own "
        "reason, so the count and the cause stay visible."
    )
