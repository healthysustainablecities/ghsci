"""Tier 2 — an applied migration is history and may not be edited.

The runner already refuses a database whose recorded checksum no longer matches
the file (``MigrationChecksumMismatch``). That check is correct and it fires at
exactly the wrong moment: on startup, on the deployment that holds the data,
after the release has been built and the symlink flipped.

That is not hypothetical. Scoping project codenames by owner was implemented by
editing ``global/0001_orchestration.sql`` and
``control_sqlite/0001_control_plane.sql`` in place — the convention for those
series at the time. Every test passed, CI was green, and production could not
open its databases. Recovery cost a data reset.

CI never saw it because CI builds every database from scratch, so the edited
baseline and its ledger always agreed. Only a database that predates the edit
disagrees, and there are none in CI.

``CHECKSUMS.txt`` is the missing memory: the hash of every migration as
released. Editing one fails here, in review, with a message naming the fix.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3] / "src/ghsci/migrations"
_MANIFEST = _ROOT / "CHECKSUMS.txt"
_V1 = _ROOT / "v1"


def _recorded() -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in _MANIFEST.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, rel = line.split(None, 1)
        entries[rel.strip()] = digest
    return entries


def _on_disk() -> dict[str, str]:
    return {
        str(path.relative_to(_V1)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(_V1.rglob("*.sql"))
    }


def test_no_applied_migration_has_been_edited() -> None:
    """The check that would have caught the outage, one commit earlier."""

    recorded, actual = _recorded(), _on_disk()

    edited = sorted(
        rel
        for rel, digest in recorded.items()
        if rel in actual and actual[rel] != digest
    )
    assert not edited, (
        f"these migrations have been EDITED after release: {edited}. A deployment "
        "that already applied them recorded the old checksum and its runner will "
        "refuse to open the database. Revert the file and add the next numbered "
        "migration instead — every series is forward-only."
    )


def test_every_migration_is_accounted_for() -> None:
    """A new migration must be recorded in the same commit that adds it.

    Otherwise the manifest silently stops covering the newest files, which are
    exactly the ones most likely to be edited again before anyone notices.
    """

    recorded, actual = set(_recorded()), set(_on_disk())

    assert not (actual - recorded), (
        f"migrations missing from CHECKSUMS.txt: {sorted(actual - recorded)}. "
        "Run `make migration-checksums` and commit the result."
    )
    assert not (recorded - actual), (
        f"CHECKSUMS.txt records migrations that no longer exist: "
        f"{sorted(recorded - actual)}. Deleting an applied migration strands "
        "every database that ran it."
    )
