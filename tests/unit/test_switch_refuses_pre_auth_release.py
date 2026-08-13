"""Tier 2 — ``switch.sh`` must refuse a pre-auth release once activated.

Rolling back to a build that predates multi-user enforcement would serve every
project in the deployment to anyone who can reach the host, and nothing in that
older code would notice or complain. Since a rollback is exactly what somebody
reaches for when the new release misbehaves, "remember not to" is not a control.

Asserted structurally rather than by running the script: `switch.sh` wants a
real release tree, a venv, systemd and nginx, none of which exist here. What is
checkable — and what actually broke in review — is the *shape* of the guard:

- it reads the **sentinel file**, not ``auth.sqlite``. The sentinel lives
  outside ``data_dir`` and outside every backup, so it survives a factory reset
  and a database restore. Gating on the database would let "we restored last
  month's data" silently re-enable the rollback it exists to prevent.
- it appears **before** the flip, not after.
- ``release.sh`` actually writes the capability the guard reads — a guard that
  tests a key nothing emits refuses every release, including good ones.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
_SWITCH = (_DEPLOY / "switch.sh").read_text()
_RELEASE = (_DEPLOY / "release.sh").read_text()

CAPABILITY = "supports_auth_enforcement"


def test_release_declares_the_capability_in_its_manifest() -> None:
    assert f'"{CAPABILITY}": True' in _RELEASE


def test_switch_gates_on_the_capability() -> None:
    assert CAPABILITY in _SWITCH


def _code_lines(text: str) -> str:
    """Executable lines only — the guard's own comment names auth.sqlite in
    order to explain why it is NOT what gets read."""

    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def test_the_gate_reads_the_sentinel_file_not_the_database() -> None:
    """A database-backed check is defeated by the restore it must survive."""

    code = _code_lines(_SWITCH)
    guard = code[code.index(CAPABILITY) - 800 : code.index(CAPABILITY)]
    assert "AUTH_SENTINEL" in guard
    assert "auth.sqlite" not in code


def test_the_gate_runs_before_the_symlink_flip() -> None:
    """Refusing after the flip is not refusing."""

    flip = re.search(r"^mv -T .*current\"", _SWITCH, re.MULTILINE)
    assert flip is not None
    assert _SWITCH.index(CAPABILITY) < flip.start()


def test_the_refusal_names_the_break_glass_procedure() -> None:
    """An operator hitting this at 2am needs the next step, not just a 'no'."""

    message = _SWITCH[_SWITCH.index(CAPABILITY) :][:1200]
    assert "DEPLOY.md" in message


def test_the_sentinel_path_is_overridable() -> None:
    """``sentinel_path`` is configurable in the app, so the script must not
    hard-code the default or the guard silently no-ops on any install whose
    root is not /opt/ghsci."""

    assert "GHSCI_AUTH_SENTINEL:-" in _SWITCH
