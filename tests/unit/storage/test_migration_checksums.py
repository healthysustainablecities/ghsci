"""Tier 2 — an applied migration is history and may not be edited.

The runner already refuses a database whose recorded checksum no longer matches
the file (``MigrationChecksumMismatch``). That check is correct and it fires at
exactly the wrong moment: on startup, on the deployment that holds the data,
after the release has been built and the symlink flipped.

That is not hypothetical. Scoping project codenames by owner was implemented by
editing ``global/0001_orchestration.sql`` and
``control_sqlite/0001_control_plane.sql`` in place — the convention for those
series at the time. Every test passed, CI was green, and production could not
open its databases. Recovery cost a data reset. It then happened AGAIN
(#293/#294): four baselines edited in place with the manifest restamped in the
same commits, which the old whole-manifest regenerator made a one-command
bypass. Every pre-edit database was bricked a second time.

CI never saw either incident because CI builds every database from scratch, so
the edited baseline and its ledger always agree. Only a database that predates
the edit disagrees, and there are none in CI.

Three layers close the hole:

* ``CHECKSUMS.txt`` per series (DuckDB/SQLite AND Postgres) is the memory: the
  hash of every migration as released. Editing one fails here, in review.
* ``scripts/record_migration_checksums.py`` is append-only — it refuses to
  restamp an existing row, so the manifest cannot be casually regenerated
  around the guard.
* The git tripwire below fails when any tracked migration ``*.sql`` shows a
  non-addition status against the merge base, catching edit+restamp even when
  both files move together.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[3]

#: (series id, manifest path, directory recorded paths are relative to)
_SERIES = (
    pytest.param(
        _REPO / "src/ghsci/migrations/CHECKSUMS.txt",
        _REPO / "src/ghsci/migrations/v1",
        id="duckdb-sqlite",
    ),
    pytest.param(
        _REPO / "src/ghsci_server/storage_postgres/migrations/CHECKSUMS.txt",
        _REPO / "src/ghsci_server/storage_postgres/migrations",
        id="postgres",
    ),
)

_MIGRATION_DIRS = (
    "src/ghsci/migrations",
    "src/ghsci_server/storage_postgres/migrations",
)


def _recorded(manifest: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in manifest.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, rel = line.split(None, 1)
        entries[rel.strip()] = digest
    return entries


def _on_disk(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*.sql"))
    }


@pytest.mark.parametrize(("manifest", "root"), _SERIES)
def test_no_applied_migration_has_been_edited(manifest: Path, root: Path) -> None:
    """The check that would have caught both outages, one commit earlier."""

    recorded, actual = _recorded(manifest), _on_disk(root)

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


@pytest.mark.parametrize(("manifest", "root"), _SERIES)
def test_every_migration_is_accounted_for(manifest: Path, root: Path) -> None:
    """A new migration must be recorded in the same commit that adds it.

    Otherwise the manifest silently stops covering the newest files, which are
    exactly the ones most likely to be edited again before anyone notices.
    """

    recorded, actual = set(_recorded(manifest)), set(_on_disk(root))

    assert not (actual - recorded), (
        f"migrations missing from {manifest.name}: {sorted(actual - recorded)}. "
        "Run `make migration-checksums` and commit the result."
    )
    assert not (recorded - actual), (
        f"{manifest.name} records migrations that no longer exist: "
        f"{sorted(recorded - actual)}. Deleting an applied migration strands "
        "every database that ran it."
    )


def test_no_tracked_migration_was_modified_since_merge_base() -> None:
    """Edit-and-restamp lands both file and manifest in one commit, which the
    manifest comparison alone cannot see. Git can: against the merge base with
    ``origin/main``, every changed migration ``*.sql`` must be an Addition.

    Skips when the comparison is unavailable (no git, no remote, shallow
    clone) rather than guessing.
    """

    if shutil.which("git") is None:
        pytest.skip("git is not available")
    base = subprocess.run(
        ["git", "-C", str(_REPO), "merge-base", "HEAD", "origin/main"],
        capture_output=True,
        text=True,
    )
    if base.returncode != 0:
        pytest.skip("git merge-base HEAD origin/main is unavailable")

    diff = subprocess.run(
        [
            "git",
            "-C",
            str(_REPO),
            "diff",
            "--name-status",
            base.stdout.strip(),
            "--",
            *_MIGRATION_DIRS,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    modified = [
        line
        for line in diff.stdout.splitlines()
        if line.strip()
        # A rename/copy line carries two paths; flag when EITHER side is a
        # .sql (renaming a migration away is as forbidden as editing it).
        and any(p.endswith(".sql") for p in line.split("\t")[1:])
        and not line.startswith("A")
    ]
    assert not modified, (
        f"tracked migration files changed with a non-addition status: {modified}. "
        "Applied migrations are immutable — revert and add the next numbered "
        "migration instead."
    )
