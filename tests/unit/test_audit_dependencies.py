"""`make audit`: the locks against known vulnerabilities, with expiring exceptions.

What the gate must never do is go quiet: an accepted vulnerability that stays
accepted forever, or a lock that is no longer audited. These pin both.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from scripts.audit_dependencies import (
    ALLOWLIST,
    MAX_ACCEPTANCE_DAYS,
    Allowlist,
    audit_commands,
    load_allowlist,
)

pytestmark = pytest.mark.unit

_TODAY = dt.date(2026, 10, 25)


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "allowlist.toml"
    path.write_text(body)
    return path


def test_an_empty_allowlist_ignores_nothing(tmp_path: Path) -> None:
    allowlist = load_allowlist(_write(tmp_path, ""), today=_TODAY)
    assert allowlist == Allowlist(active=(), expired=())


def test_an_accepted_vulnerability_is_ignored_until_it_expires(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
[[vulnerability]]
id = "GHSA-aaaa-bbbb-cccc"
package = "example"
reason = "only reachable on Windows, which nothing here runs"
expires = 2026-11-30
""",
    )
    allowlist = load_allowlist(path, today=_TODAY)
    assert [e.id for e in allowlist.active] == ["GHSA-aaaa-bbbb-cccc"]
    assert allowlist.expired == ()

    later = load_allowlist(path, today=dt.date(2026, 12, 1))
    assert later.active == ()
    assert [e.id for e in later.expired] == ["GHSA-aaaa-bbbb-cccc"]


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ('id = "X"\npackage = "p"\nexpires = 2026-11-01', "reason"),
        ('id = "X"\npackage = "p"\nreason = "  "\nexpires = 2026-11-01', "reason"),
        ('id = "X"\nreason = "r"\nexpires = 2026-11-01', "package"),
        ('id = "X"\npackage = "p"\nreason = "r"', "expires"),
        ('id = "X"\npackage = "p"\nreason = "r"\nexpires = "soon"', "expires"),
        ('id = "X"\npackage = "p"\nreason = "r"\nexpires = 2027-06-01', "days"),
        (
            'id = "X"\npackage = "p"\nreason = "r"\nexpires = 2026-11-01\nnote = 1',
            "note",
        ),
    ],
)
def test_an_acceptance_states_why_and_until_when(
    tmp_path: Path, entry: str, message: str
) -> None:
    """No reason, no package, no date, or a date past the horizon: refused,
    because each is how an exception outlives the reason for it."""
    with pytest.raises(ValueError, match=message):
        load_allowlist(_write(tmp_path, f"[[vulnerability]]\n{entry}\n"), today=_TODAY)


def test_the_repositorys_allowlist_is_valid_and_current() -> None:
    """An expired entry fails `make audit` on the day it expires, so a stale
    file is a red CI run. This says why in the unit tier first."""
    allowlist = load_allowlist(ALLOWLIST, today=dt.date.today())
    assert allowlist.expired == (), [e.id for e in allowlist.expired]
    assert MAX_ACCEPTANCE_DAYS <= 90


def test_every_lock_is_audited_with_its_hashes(tmp_path: Path) -> None:
    """What ships (the server extra), what CI and the release build run (the
    test extra and the build requirements), each from its hashes, never by
    re-resolving: pip is never asked to install anything."""
    allowlist = Allowlist(active=(), expired=())
    commands = audit_commands(tmp_path, allowlist)
    assert len(commands) == 2
    for command in commands:
        assert command[:3] == [command[0], "-m", "pip_audit"]
        assert "--require-hashes" in command
        assert "--disable-pip" in command
        assert "--strict" in command
    targets = [command[command.index("-r") + 1] for command in commands]
    assert targets[0].endswith("requirements-audit.lock.txt")
    assert targets[1].endswith("build-requirements.lock.txt")


def test_accepted_ids_reach_every_audit(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
[[vulnerability]]
id = "PYSEC-2026-1"
package = "example"
reason = "r"
expires = 2026-11-01
""",
    )
    commands = audit_commands(tmp_path, load_allowlist(path, today=_TODAY))
    for command in commands:
        assert command[command.index("--ignore-vuln") + 1] == "PYSEC-2026-1"
