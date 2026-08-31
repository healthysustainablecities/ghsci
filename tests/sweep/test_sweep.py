"""Assert the invariants over a sweep artifact.

Deliberately thin. The work happened in ``python -m tests.sweep.driver``; this
turns its JSONL into a pass/fail with a readable failure message, after
subtracting anything ``known_issues.yml`` currently waives.

Skips when ``--sweep-artifact`` is absent so a bare ``pytest`` — which collects
``tests/`` per ``pytest.ini`` — stays green without a many-hour network run.
That skip is not the hole it looks like: ``python -m tests.sweep.driver`` runs first,
so a driver failure fails the target before pytest is ever reached.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import yaml

from tests.sweep.invariants import evaluate
from tests.sweep.models import CaseRecord, KnownIssue

pytestmark = pytest.mark.sweep

KNOWN_ISSUES_PATH = Path(__file__).parent / "known_issues.yml"


def load_known_issues(path: Path = KNOWN_ISSUES_PATH) -> list[KnownIssue]:
    raw = yaml.safe_load(path.read_text()) or []
    return [KnownIssue.model_validate(entry) for entry in raw]


@pytest.fixture(scope="module")
def artifact(request: pytest.FixtureRequest) -> list[CaseRecord]:
    path = request.config.getoption("--sweep-artifact")
    if not path:
        pytest.skip(
            "no --sweep-artifact given "
            "(run `python -m tests.sweep.driver` or pass the path)"
        )
    lines = [line for line in Path(str(path)).read_text().splitlines() if line.strip()]
    if not lines:
        pytest.fail(f"sweep artifact {path} is empty — the driver recorded no cases")
    return [CaseRecord.model_validate_json(line) for line in lines]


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


def test_every_case_satisfies_every_invariant(artifact: list[CaseRecord]) -> None:
    today = datetime.now(UTC).date()
    waivers = [i for i in load_known_issues() if not i.is_expired(today)]

    failures: list[str] = []
    waived: list[str] = []
    for record in artifact:
        for result in evaluate(record):
            if result.ok:
                continue
            line = f"{record.case_key}: {result.name}: {result.detail}"
            covered = next(
                (
                    issue
                    for issue in waivers
                    if issue.matches(record.region_key, record.variant, result.name)
                ),
                None,
            )
            if covered is not None:
                waived.append(f"{line}  [waived until {covered.expires_on}]")
            else:
                failures.append(line)

    if waived:
        # Printed, never silent: a waiver you cannot see is a waiver nobody
        # revisits before its expiry.
        print("\nWaived failures:\n  " + "\n  ".join(waived))

    assert not failures, "\n".join(
        [
            f"{len(failures)} unwaived invariant failure(s) "
            f"across {len(artifact)} case(s):",
            *failures,
        ]
    )
