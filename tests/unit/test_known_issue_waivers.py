"""Waivers in tests/sweep/known_issues.yml expire on every push, not only when
the sweep runs: the sweep needs an artifact no CI job produces, so a check
that lived only there never ran."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from tests.sweep.test_sweep import load_known_issues

pytestmark = pytest.mark.unit


def test_no_waiver_has_expired(today: date | None = None) -> None:
    """Checked before the invariants, and independently of them.

    An expired waiver is a failure even when the sweep is otherwise green:
    the whole value of the expiry is that it forces someone to look again. If
    this only fired alongside the underlying failure, a waiver would quietly
    outlive the problem it was written for.
    """
    now = today or datetime.now(UTC).date()
    expired = [
        f"{issue.region_key}/{issue.variant}:{issue.invariant} "
        f"(owner {issue.owner}, expired {issue.expires_on})"
        for issue in load_known_issues()
        if issue.is_expired(now)
    ]
    assert not expired, "\n".join(
        ["Expired waivers in known_issues.yml — fix or consciously extend:", *expired]
    )
