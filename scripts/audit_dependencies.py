"""Audit every lock against known vulnerabilities (`make audit`, ci.yml's contract job).

Three trees run somewhere that matters. The server extra ships: release.sh
installs it. The test extra and the build requirements run on the CI runners and
in the release build, which share the production host. Each is audited from its
lock, with its hashes, against PyPI's advisory feed (OSV's records for PyPI).

Any known vulnerability fails, whatever its severity. pip-audit reports none, and
a vulnerability in what ships is reviewed either way; the exception below is the
release valve. `--strict` also fails a package that cannot be audited, so the
gate cannot go quiet by losing track of one.

An exception goes in .github/vulnerability-allowlist.toml with the package, a
reason and an expiry at most MAX_ACCEPTANCE_DAYS ahead. Until it expires its id is
ignored; from that day the audit fails on it again, so an acceptance is decided
again, never forgotten. The npm tree is audited by ci.yml's frontend-checks job
(`npm audit --omit=dev`).

Usage: python scripts/audit_dependencies.py
"""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
ALLOWLIST = _REPO / ".github" / "vulnerability-allowlist.toml"
BUILD_LOCK = _REPO / "build-requirements.lock.txt"
#: uv.lock rendered with its hashes, both extras: what ships plus what CI runs.
_EXPORTED = "requirements-audit.lock.txt"

#: The longest an exception may run before it is decided again.
MAX_ACCEPTANCE_DAYS = 90
_FIELDS = frozenset({"id", "package", "reason", "expires"})


@dataclass(frozen=True)
class Accepted:
    """One known vulnerability accepted for a while, and why."""

    id: str
    package: str
    reason: str
    expires: dt.date


@dataclass(frozen=True)
class Allowlist:
    active: tuple[Accepted, ...]
    expired: tuple[Accepted, ...]


def load_allowlist(path: Path, *, today: dt.date) -> Allowlist:
    """The exceptions in ``path``, split into those still in force on ``today``
    (the expiry day included) and those past it.

    Raises ``ValueError`` for an entry without a package, a reason or a TOML
    date, one with a field the format does not have, or one that expires more
    than ``MAX_ACCEPTANCE_DAYS`` after ``today``: each is how an exception
    outlives the reason for it."""
    entries = tomllib.loads(path.read_text()).get("vulnerability", [])
    active: list[Accepted] = []
    expired: list[Accepted] = []
    for n, entry in enumerate(entries, 1):
        where = f"{path.name}, entry {n}"
        unknown = set(entry) - _FIELDS
        if unknown:
            raise ValueError(f"{where}: unknown field(s) {sorted(unknown)}")
        for field in ("id", "package", "reason"):
            value = entry.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{where}: `{field}` is required, as non-empty text")
        expires = entry.get("expires")
        # tomllib reads a bare TOML date as datetime.date, a quoted one as str.
        if not isinstance(expires, dt.date) or isinstance(expires, dt.datetime):
            raise ValueError(
                f"{where}: `expires` is required, as a TOML date (2026-12-31)"
            )
        if (expires - today).days > MAX_ACCEPTANCE_DAYS:
            raise ValueError(
                f"{where}: `expires` {expires} is more than {MAX_ACCEPTANCE_DAYS} days "
                "away; an acceptance is decided again at least that often"
            )
        accepted = Accepted(
            id=entry["id"].strip(),
            package=entry["package"].strip(),
            reason=entry["reason"].strip(),
            expires=expires,
        )
        (active if expires >= today else expired).append(accepted)
    return Allowlist(active=tuple(active), expired=tuple(expired))


def audit_commands(work: Path, allowlist: Allowlist) -> list[list[str]]:
    """One pip-audit run per lock: uv.lock's export (written into ``work``) and the
    build requirements. ``--disable-pip`` with ``--require-hashes``: the hashed
    files are read as they are, never resolved again."""
    ignores = [
        arg for accepted in allowlist.active for arg in ("--ignore-vuln", accepted.id)
    ]
    base = [
        sys.executable,
        "-m",
        "pip_audit",
        "--vulnerability-service",
        "pypi",
        "--require-hashes",
        "--disable-pip",
        "--strict",
        "--progress-spinner",
        "off",
        *ignores,
        "-r",
    ]
    return [[*base, str(work / _EXPORTED)], [*base, str(BUILD_LOCK)]]


def _export_uv_lock(work: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "uv",
            "export",
            "--locked",
            "--quiet",
            "--format",
            "requirements.txt",
            "--no-emit-project",
            "--no-dev",
            "--extra",
            "server",
            "--extra",
            "test",
            "-o",
            str(work / _EXPORTED),
        ],
        cwd=_REPO,
        check=True,
    )


def main() -> int:
    allowlist = load_allowlist(ALLOWLIST, today=dt.date.today())
    for accepted in allowlist.active:
        print(
            f"accepted until {accepted.expires}: {accepted.id} in "
            f"{accepted.package} ({accepted.reason})"
        )
    if allowlist.expired:
        for accepted in allowlist.expired:
            print(
                f"EXPIRED on {accepted.expires}: {accepted.id} in {accepted.package}. "
                f"Fix it, or renew the entry in {ALLOWLIST.relative_to(_REPO)} "
                "with today's reason.",
                file=sys.stderr,
            )
        return 1
    labels = ("uv.lock, server and test extras", BUILD_LOCK.name)
    status = 0
    with tempfile.TemporaryDirectory(prefix="ghsci-audit-") as tmp:
        work = Path(tmp)
        _export_uv_lock(work)
        for label, command in zip(labels, audit_commands(work, allowlist), strict=True):
            print(f"==> {label}", flush=True)
            status |= subprocess.run(command, check=False).returncode
    return status


if __name__ == "__main__":
    sys.exit(main())
