"""Tier 2 — the pull deploy ships only signed commits (plan SEC-2).

Every commit on main is a pull request merged on GitHub, which signs it with its
web-flow key. A push straight to `main` or `production`, or one made with CI's
token, carries no such signature. So once the box trusts GitHub's key (and any
maintainer's), deploy.sh refuses a commit no trusted key signed. These run it
for real, as test_deploy_converge.py does, with commits signed by throwaway GPG
keys standing in for GitHub's.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.unit.test_deploy_converge import Box, _git

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(
        shutil.which("git") is None or shutil.which("gpg") is None,
        reason="git and gpg required",
    ),
]


def _gpg(home: Path, *args: str) -> str:
    return subprocess.run(
        ["gpg", "--homedir", str(home), "--batch", "--quiet", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _new_key(home: Path, name: str) -> str:
    home.mkdir(mode=0o700)
    _gpg(
        home,
        "--passphrase",
        "",
        "--quick-gen-key",
        f"{name} <{name}@t>",
        "ed25519",
        "sign",
        "never",
    )
    listing = _gpg(home, "--with-colons", "--list-secret-keys")
    return next(
        line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr")
    )


class SignedBox(Box):
    """Box, plus a signing key ("GitHub") the box may trust and one it never does.

    The key homes live under ``keys``, a short directory: with no
    ``/run/user/<uid>`` (a CI runner's service user has none), gpg-agent puts
    its sockets in the home itself, and pytest's own temporary paths are long
    enough to pass the 107 characters a socket path may hold, so the agent
    cannot start."""

    def __init__(self, tmp: Path, keys: Path) -> None:
        super().__init__(tmp)
        self.github_home = keys / "github"
        self.github = _new_key(self.github_home, "github")
        self.stranger_home = keys / "stranger"
        self.stranger = _new_key(self.stranger_home, "stranger")
        self.trust = keys / "trusted"

    def trust_github(self) -> None:
        """What DEPLOY.md's provisioning does with GitHub's published key."""
        (self.trust / "gnupg").mkdir(parents=True, mode=0o700)
        public = _gpg(self.github_home, "--armor", "--export", self.github)
        subprocess.run(
            [
                "gpg",
                "--homedir",
                str(self.trust / "gnupg"),
                "--batch",
                "--quiet",
                "--import",
            ],
            input=public,
            check=True,
            capture_output=True,
            text=True,
        )

    def commit(self, message: str, *, signed_by: tuple[Path, str] | None) -> str:
        (self.upstream / "n").write_text(message)
        _git(self.upstream, "add", "-A")
        args = ["commit", "-q", "-m", message]
        env = dict(os.environ)
        if signed_by is not None:
            home, key = signed_by
            args = ["-c", f"user.signingkey={key}", *args, "-S"]
            env["GNUPGHOME"] = str(home)
        subprocess.run(
            ["git", *args],
            cwd=self.upstream,
            env={
                **env,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
            check=True,
            capture_output=True,
            text=True,
        )
        return _git(self.upstream, "rev-parse", "HEAD")

    def run(
        self, *args: str, allow_unsigned: bool = False, switch_rc: int = 0
    ) -> tuple[int, str]:
        os.environ["GHSCI_DEPLOY_TRUST_DIR"] = str(self.trust)
        # Always set: the harness this one extends defaults the override to on.
        os.environ["GHSCI_DEPLOY_ALLOW_UNSIGNED"] = "1" if allow_unsigned else "0"
        try:
            return super().run(*args, switch_rc=switch_rc)
        finally:
            os.environ.pop("GHSCI_DEPLOY_TRUST_DIR", None)
            os.environ.pop("GHSCI_DEPLOY_ALLOW_UNSIGNED", None)


@pytest.fixture(autouse=True)
def _no_host_git_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A host that signs its own commits (a developer's `commit.gpgsign`, an SSH
    signing program) would sign the "unsigned" ones here: an empty config."""
    empty = tmp_path / "gitconfig"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def box(tmp_path: Path) -> Iterator[SignedBox]:
    keys = Path(tempfile.mkdtemp(prefix="gpg-", dir="/tmp"))
    try:
        yield SignedBox(tmp_path, keys)
    finally:
        # Each home started its own gpg-agent; on a shared runner none may
        # outlive the test.
        homes = (keys / "github", keys / "stranger", keys / "trusted" / "gnupg")
        for home in (h for h in homes if h.is_dir()):
            subprocess.run(
                ["gpgconf", "--homedir", str(home), "--kill", "all"],
                capture_output=True,
                check=False,
            )
        shutil.rmtree(keys, ignore_errors=True)


def test_a_commit_signed_by_a_trusted_key_is_deployed(box: SignedBox) -> None:
    box.trust_github()
    box.live_on(box.c[0])
    signed = box.commit("merged on GitHub", signed_by=(box.github_home, box.github))
    box.promote(signed)

    rc, out = box.run()

    assert rc == 0, out
    assert box.live() == signed


def test_an_unsigned_commit_is_refused_and_nothing_is_built(box: SignedBox) -> None:
    """A push straight to main, then to production: on main, promoted, unsigned."""
    box.trust_github()
    box.live_on(box.c[0])
    pushed = box.commit("pushed straight to main", signed_by=None)
    box.promote(pushed)

    rc, out = box.run()

    assert rc == 1
    assert f"FAIL: {pushed} is not signed by a trusted key" in out
    assert "release " not in box.host() and "switch " not in box.host()
    assert box.live() == box.c[0]
    assert box.state() == ""


def test_a_signature_by_a_key_the_box_does_not_trust_is_refused(box: SignedBox) -> None:
    box.trust_github()
    box.live_on(box.c[0])
    forged = box.commit(
        "signed, but not by GitHub", signed_by=(box.stranger_home, box.stranger)
    )
    box.promote(forged)

    rc, out = box.run()

    assert rc == 1
    assert "is not signed by a trusted key" in out
    assert box.live() == box.c[0]


def test_a_dry_run_says_it_would_refuse(box: SignedBox) -> None:
    box.trust_github()
    box.live_on(box.c[0])
    pushed = box.commit("unsigned", signed_by=None)
    box.promote(pushed)

    rc, out = box.run("--dry-run")

    assert rc == 1
    assert "is not signed by a trusted key" in out


def test_a_rollback_by_hand_is_checked_too(box: SignedBox) -> None:
    box.trust_github()
    signed = box.commit("signed", signed_by=(box.github_home, box.github))
    box.live_on(signed)

    rc, out = box.run(box.c[1])

    assert rc == 1
    assert f"FAIL: {box.c[1]} is not signed by a trusted key" in out


def test_the_operator_can_ship_an_unsigned_commit_knowingly(box: SignedBox) -> None:
    """Root on the box can do anything anyway; the override is for the day
    GitHub rotates its key before the box has the new one, and it is loud."""
    box.trust_github()
    box.live_on(box.c[0])
    pushed = box.commit("unsigned", signed_by=None)
    box.promote(pushed)

    rc, out = box.run(allow_unsigned=True)

    assert rc == 0, out
    assert "NOT signed by a trusted key; deploying anyway" in out
    assert box.live() == pushed


def test_without_trusted_keys_it_refuses_and_says_how_to_fix(box: SignedBox) -> None:
    """A box whose trust store is missing (never provisioned, or removed) must
    not fall back to shipping whatever the ref points at."""
    box.live_on(box.c[0])
    box.promote(box.c[2])

    rc, out = box.run()

    assert rc != 0, out
    assert f"no trusted keys in {box.trust}" in out
    assert "docs/DEPLOY.md" in out
    assert "build " not in box.log.read_text()
    assert box.live() == box.c[0]


def test_without_trusted_keys_the_operator_can_still_ship_knowingly(
    box: SignedBox,
) -> None:
    box.live_on(box.c[0])
    box.promote(box.c[2])

    rc, out = box.run(allow_unsigned=True)

    assert rc == 0, out
    assert "commit signatures are NOT verified" in out
    assert "GHSCI_DEPLOY_ALLOW_UNSIGNED=1" in out
    assert box.live() == box.c[2]


def test_an_idle_tick_checks_nothing(box: SignedBox) -> None:
    box.trust_github()
    box.live_on(box.c[2])
    box.promote(box.c[2])

    rc, out = box.run()

    assert rc == 0, out
    assert "already live" in out
    assert "signed" not in out
