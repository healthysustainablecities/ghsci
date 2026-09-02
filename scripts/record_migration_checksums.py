"""Append-only recorder for the migration checksum manifests.

Records NEW migrations into CHECKSUMS.txt for every series. Deliberately
refuses to do anything else: a changed row means an applied migration was
edited (forward-only violation — revert the file and add the next numbered
migration instead), and a vanished file means an applied migration was
deleted (which strands every database that ran it). The old inline Makefile
regenerator rewrote the whole manifest from the files, which made "edit the
baseline and restamp" a one-command bypass of the guard; that affordance is
the hole this script closes.

Usage: python scripts/record_migration_checksums.py
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]

#: (manifest, directory the recorded paths are relative to)
SERIES: tuple[tuple[Path, Path], ...] = (
    (
        _REPO / "src/ghsci/migrations/CHECKSUMS.txt",
        _REPO / "src/ghsci/migrations/v1",
    ),
    (
        _REPO / "src/ghsci_server/storage_postgres/migrations/CHECKSUMS.txt",
        _REPO / "src/ghsci_server/storage_postgres/migrations",
    ),
)

_FORWARD_ONLY = (
    "every series is forward-only: revert the file and add the next "
    "numbered migration instead (tests/unit/storage/test_migration_checksums.py)"
)


def _recorded(manifest: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    if not manifest.exists():
        return entries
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


def main() -> int:
    refused = False
    for manifest, root in SERIES:
        recorded, actual = _recorded(manifest), _on_disk(root)
        rel_manifest = manifest.relative_to(_REPO)

        edited = sorted(
            rel for rel, d in recorded.items() if rel in actual and actual[rel] != d
        )
        deleted = sorted(set(recorded) - set(actual))
        if edited or deleted:
            refused = True
            for rel in edited:
                print(
                    f"{rel_manifest}: REFUSING to restamp edited {rel} — {_FORWARD_ONLY}"
                )
            for rel in deleted:
                print(
                    f"{rel_manifest}: REFUSING to drop recorded {rel} — {_FORWARD_ONLY}"
                )
            continue

        new = sorted(set(actual) - set(recorded))
        if new:
            with manifest.open("a") as fh:
                for rel in new:
                    fh.write(f"{actual[rel]}  {rel}\n")
            print(
                f"{rel_manifest}: recorded {len(new)} new migration(s): {', '.join(new)}"
            )
        else:
            print(f"{rel_manifest}: up to date ({len(recorded)} recorded)")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
