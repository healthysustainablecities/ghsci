#!/usr/bin/env python3
"""Apply narrow, idempotent migrations to the persistent deployment env.

The host ``.env`` deliberately survives immutable releases.  That also means a
value copied from an old production example keeps overriding a safer application
default forever unless deployment migrates it explicitly.  Only exact retired
defaults belong here: operator-selected values must never be rewritten.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

_RETIRED_DEFAULTS = {
    "GHSCI_EXECUTOR__WORKER_MEMORY_LIMIT_BYTES": (
        "12884901888",
        "25769803776",
    ),
    "GHSCI_EXECUTOR__WORKER_SCRATCH_LIMIT_BYTES": (
        "21474836480",
        "42949672960",
    ),
}


def migrate_host_env(path: Path) -> list[str]:
    """Upgrade exact retired defaults and return the keys that changed."""

    if not path.exists():
        return []

    original = path.read_text(encoding="utf-8")
    updated = original
    changed: list[str] = []
    for key, (retired, replacement) in _RETIRED_DEFAULTS.items():
        pattern = re.compile(
            rf"^(?P<prefix>[ \t]*{re.escape(key)}[ \t]*=[ \t]*)"
            rf"(?P<quote>['\"]?){retired}(?P=quote)"
            rf"(?P<suffix>[ \t]*(?:\#[^\n]*)?)$",
            re.MULTILINE,
        )
        updated, count = pattern.subn(
            rf"\g<prefix>\g<quote>{replacement}\g<quote>\g<suffix>",
            updated,
        )
        if count:
            changed.append(key)

    if updated == original:
        return []

    stat = path.stat()
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.chown(temporary, stat.st_uid, stat.st_gid)
        os.chmod(temporary, stat.st_mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)

    return changed


def main() -> int:
    if len(sys.argv) != 2:
        sys.stderr.write(f"usage: {Path(sys.argv[0]).name} /path/to/.env\n")
        return 2
    for key in migrate_host_env(Path(sys.argv[1])):
        sys.stdout.write(f"migrated retired host default: {key}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
