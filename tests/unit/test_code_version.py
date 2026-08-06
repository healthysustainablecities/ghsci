"""Tier 2 — ``code_version`` must survive an immutable release.

An immutable release has no ``.git``, so ``git rev-parse`` returns ``unknown``
there and every run and incident row would record ``unknown`` as the deployed
revision — losing exactly the thing an incident exists to identify. The release
build writes ``GHSCI_CODE_VERSION`` into a release-local env file that both
systemd units load, and refuses to ship a candidate that cannot name itself.

``code_version()`` is ``lru_cache``d on purpose — it is process-constant, and
every row written by a process must agree with what ``/api/v1/health`` reports —
so each test clears the cache rather than relying on ordering.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ghsci.code_version import CODE_VERSION_ENV, code_version

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    code_version.cache_clear()


def test_env_override_wins_over_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Precedence, not merely presence. The checkout this test runs in HAS a git
    sha, so an implementation that consulted git first would still return
    something plausible — and the release would silently record the build
    machine's revision instead of its own."""
    monkeypatch.setenv(CODE_VERSION_ENV, "abc1234/9.9.9")
    assert code_version() == "abc1234/9.9.9"


def test_blank_override_falls_through_to_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty or whitespace variable is what a mis-written env file produces.
    Treating it as a value would stamp every row with the empty string."""
    monkeypatch.setenv(CODE_VERSION_ENV, "   ")
    resolved = code_version()
    assert resolved.strip()
    assert resolved != "   "


def test_resolves_without_git_when_the_override_is_set(tmp_path: Path) -> None:
    """THE release case, exercised the way systemd exercises it.

    Runs in a subprocess with a cwd outside any git checkout and ``PATH`` emptied,
    so ``git rev-parse`` genuinely cannot succeed — an in-process test cannot
    reproduce that, because pytest runs inside the repo.
    """
    src = str(Path(__file__).resolve().parents[2] / "src")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from ghsci.code_version import code_version; print(code_version())",
        ],
        cwd=tmp_path,
        env={
            "PATH": "",
            "PYTHONPATH": src,
            CODE_VERSION_ENV: "deadbee/1.2.3",
            "HOME": str(tmp_path),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "deadbee/1.2.3"


def test_without_git_and_without_the_override_it_is_unknown(tmp_path: Path) -> None:
    """The failure the release build gates on. Documented as a test so the gate's
    reason is visible: this is the state a candidate must never ship in."""
    src = str(Path(__file__).resolve().parents[2] / "src")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from ghsci.code_version import code_version; print(code_version())",
        ],
        cwd=tmp_path,
        env={"PATH": "", "PYTHONPATH": src, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip().startswith("unknown/")
