"""Tier 2 — the pull deploy decides correctly what, and whether, to ship.

`deploy.sh` converges the box on `origin/production`
(ADR 0013). These run it for real against a scratch git repository whose
commits carry stub `deploy/release.sh` and `deploy/switch.sh`, with the host
commands it uses (`id`, `runuser`, `systemctl`) stubbed. Every branch of the
decision is a row here: what ships, what is skipped and why, and what a person
deploying by hand gets.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("git") is None, reason="git required"),
]

_DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "deploy.sh"

# Committed into the scratch repository: what the candidate commit's own
# deploy scripts do. release.sh builds a release recording its commit;
# switch.sh points `current` at it, failing on demand.
_RELEASE = """#!/usr/bin/env bash
set -eu
echo "release $1 $2" >> "$LOG"
echo "build-home $HOME" >> "$LOG"
echo "build nice $(ps -o nice= -p $$ | tr -d " ")" >> "$LOG"
R="$GHSCI_APP_DIR/releases/$2"
mkdir -p "$R"
tar -tf "$GHSCI_SOURCE_TARBALL" >/dev/null
printf '{"commit": "%s"}' "$1" > "$R/release-manifest.json"
"""
_SWITCH = """#!/usr/bin/env bash
set -eu
echo "switch $1" >> "$LOG"
echo "switch commit $GHSCI_SWITCH_COMMIT" >> "$LOG"
echo "switch nice $(ps -o nice= -p $$ | tr -d " ")" >> "$LOG"
[ "${SWITCH_RC:-0}" = 0 ] || exit "$SWITCH_RC"
ln -sfn "$GHSCI_APP_DIR/releases/$1" "$GHSCI_APP_DIR/current.tmp"
rm -f "$GHSCI_APP_DIR/current"
mv "$GHSCI_APP_DIR/current.tmp" "$GHSCI_APP_DIR/current"
"""
_STUBS = {
    "id": '#!/usr/bin/env bash\nif [ "$1" = "-u" ]; then echo 0; exit 0; fi\nexec /usr/bin/id "$@"\n',
    "runuser": '#!/usr/bin/env bash\nwhile [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"\n',
    "setsid": '#!/usr/bin/env bash\nshift\nexec "$@"\n',  # macOS has none
    "systemctl": '#!/usr/bin/env bash\nprintf "systemctl %s\\n" "$*" >> "$LOG"\n',
    "chgrp": '#!/usr/bin/env bash\nprintf "chgrp %s\\n" "$*" >> "$LOG"\n',
    "chown": '#!/usr/bin/env bash\nprintf "chown %s\\n" "$*" >> "$LOG"\n',
    "timeout": '#!/usr/bin/env bash\nshift\nexec "$@"\n',  # macOS has none
}


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


class Box:
    """A scratch upstream, root's mirror of it, and an app directory."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.upstream = tmp / "upstream"
        (self.upstream / "deploy").mkdir(parents=True)
        _git(self.upstream, "init", "-q", "-b", "main")
        for name, body in (("release.sh", _RELEASE), ("switch.sh", _SWITCH)):
            script = self.upstream / "deploy" / name
            script.write_text(body)
            script.chmod(0o755)
        self.c: list[str] = []
        for n in range(3):
            (self.upstream / "n").write_text(str(n))
            _git(self.upstream, "add", "-A")
            _git(self.upstream, "commit", "-q", "-m", f"c{n}")
            self.c.append(_git(self.upstream, "rev-parse", "HEAD"))
        self.pull_root = tmp / "pull"
        self.pull_root.mkdir()
        _git(
            tmp,
            "clone",
            "-q",
            "--bare",
            str(self.upstream),
            str(self.pull_root / "source.git"),
        )
        self.app = tmp / "app"
        (self.app / "releases").mkdir(parents=True)
        self.log = tmp / "host.log"
        self.log.write_text("")
        self.stubs = tmp / "bin"
        self.stubs.mkdir()
        for name, body in _STUBS.items():
            (self.stubs / name).write_text(body)
            (self.stubs / name).chmod(0o755)

    def promote(self, sha: str) -> None:
        _git(self.upstream, "update-ref", "refs/heads/production", sha)

    def live_on(self, sha: str, release_id: str = "live") -> None:
        release = self.app / "releases" / release_id
        release.mkdir(parents=True, exist_ok=True)
        (release / "release-manifest.json").write_text(json.dumps({"commit": sha}))
        current = self.app / "current"
        if current.is_symlink():
            current.unlink()
        current.symlink_to(release)

    def record(self, sha: str, phase: str) -> None:
        (self.pull_root / "state").write_text(f"{sha} {phase}\n")

    def state(self) -> str:
        path = self.pull_root / "state"
        return path.read_text().strip() if path.exists() else ""

    def live(self) -> str:
        manifest = self.app / "current" / "release-manifest.json"
        return json.loads(manifest.read_text())["commit"]

    def run(self, *args: str, switch_rc: int = 0) -> tuple[int, str]:
        proc = subprocess.run(
            ["bash", str(_DEPLOY), *args],
            capture_output=True,
            text=True,
            timeout=120,
            env={
                # This box has no trust store; signatures are test_deploy_signatures'
                # subject. Before os.environ, so that file can turn it off.
                "GHSCI_DEPLOY_ALLOW_UNSIGNED": "1",
                **os.environ,
                "PATH": f"{self.stubs}:{os.environ['PATH']}",
                "LOG": str(self.log),
                "SWITCH_RC": str(switch_rc),
                "GHSCI_APP_DIR": str(self.app),
                "GHSCI_PULL_ROOT": str(self.pull_root),
                "GHSCI_ASSET_STORE": str(self.tmp / "no-assets"),
                "GHSCI_DEPLOY_LOCK_HELD": "1",
            },
        )
        return proc.returncode, proc.stdout + proc.stderr

    def host(self) -> str:
        return self.log.read_text()


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_a_promoted_commit_ahead_of_live_is_built_and_switched_to(box: Box) -> None:
    box.live_on(box.c[0])
    box.promote(box.c[2])

    rc, out = box.run()

    assert rc == 0, out
    assert f"release {box.c[2]}" in box.host()
    assert box.live() == box.c[2]
    assert box.state() == f"{box.c[2]} done"


def test_the_build_yields_to_the_site_and_the_switch_does_not(box: Box) -> None:
    box.live_on(box.c[0])
    box.promote(box.c[2])

    rc, out = box.run()

    assert rc == 0, out
    own = os.nice(0)
    assert f"build nice {min(own + 10, 19)}\n" in box.host()
    assert f"switch nice {own}\n" in box.host()


def test_the_service_user_can_reach_its_build_and_no_one_else_can(box: Box) -> None:
    """release.sh runs as the service user from a work dir inside root's pull
    root. A pull root created 0700 failed every build with "Permission denied",
    so deploy.sh opens it to the service group, traverse only, on every run."""
    box.pull_root.chmod(0o700)
    box.live_on(box.c[0])
    box.promote(box.c[2])

    rc, out = box.run()

    assert rc == 0, out
    assert f"chgrp ghsci {box.pull_root} {box.pull_root}/work." in box.host()
    assert stat.S_IMODE(box.pull_root.stat().st_mode) == 0o710


def _chowned_to_root_before_switch(log: str, release: str, app: Path) -> bool:
    # -h and no trailing slash: a link the build planted is not followed.
    chown = f"chown -hR root:ghsci {app}/releases/{release}\n"
    return chown in log and log.index(chown) < log.index(f"switch {release}")


def test_root_owns_a_built_release_before_running_anything_in_it(box: Box) -> None:
    """The service user builds the release and the API runs as that user, so a
    release left as built would let code execution in the API edit what
    switch.sh runs as root."""
    box.live_on(box.c[0])
    box.promote(box.c[2])

    rc, out = box.run()

    assert rc == 0, out
    release = (box.app / "current").resolve().name
    assert _chowned_to_root_before_switch(box.host(), release, box.app), box.host()
    # switch.sh refuses a release whose manifest names another commit.
    assert f"switch commit {box.c[2]}" in box.host()


def test_root_owns_a_reused_release_too(box: Box) -> None:
    """A release built before root owned them is fixed when it is switched to."""
    box.live_on(box.c[2], "new")
    old = box.app / "releases" / f"old-{box.c[0][:8]}"
    old.mkdir()
    (old / "release-manifest.json").write_text(json.dumps({"commit": box.c[0]}))

    rc, out = box.run(box.c[0])

    assert rc == 0, out
    assert _chowned_to_root_before_switch(box.host(), old.name, box.app), box.host()


def test_nothing_happens_while_production_is_already_live(box: Box) -> None:
    box.live_on(box.c[2])
    box.promote(box.c[2])

    rc, out = box.run()

    assert rc == 0, out
    assert "already live" in out
    assert "release " not in box.host() and "switch " not in box.host()


def test_without_a_production_ref_there_is_nothing_to_deploy(box: Box) -> None:
    box.live_on(box.c[0])

    rc, out = box.run()

    assert rc == 0, out
    assert "nothing to deploy" in out
    assert "release " not in box.host()


@pytest.mark.parametrize("phase", ["done", "failed"])
def test_a_commit_already_attempted_is_not_retried_in_a_loop(
    box: Box, phase: str
) -> None:
    """A failed commit waits for a newer one rather than failing every minute."""
    box.live_on(box.c[0])
    box.promote(box.c[2])
    box.record(box.c[2], phase)

    rc, out = box.run()

    assert rc == 0, out
    assert "waiting for a newer commit" in out
    assert "release " not in box.host()


def test_an_interrupted_deploy_is_retried_once(box: Box) -> None:
    box.live_on(box.c[0])
    box.promote(box.c[2])
    box.record(box.c[2], "started")
    marker = box.app / ".apply-blocked"
    marker.write_text("")
    (box.app / ".switch-in-progress").write_text("")

    rc, out = box.run()

    assert rc == 0, out
    assert box.live() == box.c[2]
    assert box.state() == f"{box.c[2]} done"
    # The killed run's leftovers are repaired, not left blocking every apply.
    assert not marker.exists()
    assert not (box.app / ".switch-in-progress").exists()
    assert "systemctl enable --now ghsci-watchdog.timer" in box.host()


def test_an_operators_maintenance_is_left_alone(box: Box) -> None:
    """The timer runs every minute. It used to delete a marker a person had put
    up, and restart a watchdog they had stopped, in the middle of a restore."""
    box.live_on(box.c[2])
    box.promote(box.c[2])
    marker = box.app / ".apply-blocked"
    marker.write_text("")

    rc, out = box.run()

    assert rc == 0, out
    assert marker.exists()
    assert "ghsci-watchdog" not in box.host()


def test_a_drain_that_timed_out_is_tried_again_later(box: Box) -> None:
    """Long-running work is not a bad release: the commit must not be given up on,
    nor block new work with a drain every minute."""
    box.live_on(box.c[0])
    box.promote(box.c[2])

    rc, out = box.run(switch_rc=75)

    assert rc == 1, out
    sha, phase, retry_at = box.state().split()
    assert (sha, phase) == (box.c[2], "deferred")

    rc, out = box.run()
    assert rc == 0, out
    assert "waiting for running work" in out
    assert box.live() == box.c[0]

    box.record(box.c[2], f"deferred {int(retry_at) - 3600}")
    rc, out = box.run()
    assert rc == 0, out
    assert box.live() == box.c[2]


def test_a_build_does_not_use_the_home_the_api_can_write(box: Box) -> None:
    box.live_on(box.c[0])
    box.promote(box.c[2])

    rc, out = box.run()

    assert rc == 0, out
    assert f"build-home {box.pull_root}/build-home\n" in box.host()


def test_a_deploy_interrupted_twice_is_given_up_on(box: Box) -> None:
    box.live_on(box.c[0])
    box.promote(box.c[2])
    box.record(box.c[2], "retrying")

    rc, out = box.run()

    assert rc == 1
    assert "interrupted twice" in out
    assert box.state() == f"{box.c[2]} failed"
    assert "release " not in box.host()


def test_production_behind_a_manual_deploy_is_left_alone(box: Box) -> None:
    box.live_on(box.c[2])
    box.promote(box.c[1])

    rc, out = box.run()

    assert rc == 0, out
    assert "live is ahead" in out
    assert box.live() == box.c[2]


def test_a_commit_that_is_not_on_main_is_never_deployed(box: Box) -> None:
    """`production` can be pushed by any writer; only main's commits ship."""
    box.live_on(box.c[0])
    _git(box.upstream, "checkout", "-q", "-b", "side", box.c[0])
    (box.upstream / "side").write_text("x")
    _git(box.upstream, "add", "-A")
    _git(box.upstream, "commit", "-q", "-m", "side")
    box.promote(_git(box.upstream, "rev-parse", "HEAD"))

    rc, out = box.run()

    assert rc == 1
    assert "not on main" in out
    assert "release " not in box.host()


def test_a_manual_rollback_deploys_and_pauses_the_timer(box: Box) -> None:
    """Without the pause, the next tick would undo the rollback within a minute."""
    box.live_on(box.c[2])
    box.promote(box.c[2])

    rc, out = box.run(box.c[0])

    assert rc == 0, out
    assert box.live() == box.c[0]
    assert "systemctl disable --now ghsci-deploy.timer" in box.host()
    assert "PAUSED" in out


def test_a_release_already_built_from_the_commit_is_reused(box: Box) -> None:
    box.live_on(box.c[2], "new")
    old = box.app / "releases" / f"old-{box.c[0][:8]}"
    old.mkdir()
    (old / "release-manifest.json").write_text(json.dumps({"commit": box.c[0]}))

    rc, out = box.run(box.c[0])

    assert rc == 0, out
    assert "Reusing release old" in out
    assert "release " not in box.host()
    assert "switch old" in box.host()


def test_a_failed_switch_is_recorded_and_reported(box: Box) -> None:
    box.live_on(box.c[0])
    box.promote(box.c[2])

    rc, out = box.run(switch_rc=1)

    assert rc == 1
    assert box.state() == f"{box.c[2]} failed"


def test_a_dry_run_changes_nothing(box: Box) -> None:
    box.live_on(box.c[0])
    box.promote(box.c[2])
    marker = box.app / ".apply-blocked"
    marker.write_text("")

    rc, out = box.run("--dry-run")

    assert rc == 0, out
    assert f"target {box.c[2]}" in out and ": deploy" in out
    assert box.host() == ""
    assert box.state() == ""
    assert marker.exists()


def test_anyone_but_root_is_refused(tmp_path: Path) -> None:
    """deploy.sh runs as root from ghsci-deploy.service; the service user, which
    builds releases, must not be able to switch one."""
    proc = subprocess.run(
        ["bash", str(_DEPLOY)],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            **os.environ,
            "GHSCI_APP_DIR": str(tmp_path),
            "GHSCI_DEPLOY_LOCK_HELD": "1",
        },
    )
    if os.geteuid() == 0:
        pytest.skip("running as root")
    assert proc.returncode == 1
    assert "run as root" in proc.stderr


# --- destructive migrations are held for a person (deploy/migration_lint.py) ---

_LINT = _DEPLOY.parent / "migration_lint.py"
# The candidate's release.sh records a migration inventory, as the real one does.
_RELEASE_WITH_MIGRATIONS = """#!/usr/bin/env bash
set -eu
echo "release $1 $2" >> "$LOG"
R="$GHSCI_APP_DIR/releases/$2"
mkdir -p "$R"
printf '{"commit": "%s", "migrations": %s}' "$1" "$MIGRATIONS_JSON" > "$R/release-manifest.json"
"""
_LIVE_MIGRATIONS = {"files": {"postgres/0001_a.sql": "a"}, "destructive": {}}
_DESTRUCTIVE = {
    "files": {"postgres/0001_a.sql": "a", "postgres/0002_b.sql": "b"},
    "destructive": {"postgres/0002_b.sql": ["drop-column"]},
}
_ADDITIVE = {
    "files": {"postgres/0001_a.sql": "a", "postgres/0002_b.sql": "b"},
    "destructive": {},
}


def _commit_with_lint(box: Box) -> str:
    """A commit whose deploy scripts carry the linter, like every one from now."""
    shutil.copy(_LINT, box.upstream / "deploy" / "migration_lint.py")
    (box.upstream / "deploy" / "release.sh").write_text(_RELEASE_WITH_MIGRATIONS)
    _git(box.upstream, "add", "-A")
    _git(box.upstream, "commit", "-q", "-m", "lint")
    return _git(box.upstream, "rev-parse", "HEAD")


def _run(
    box: Box, *args: str, migrations: dict, monkeypatch: pytest.MonkeyPatch
) -> tuple[int, str]:
    monkeypatch.setenv("MIGRATIONS_JSON", json.dumps(migrations))
    return box.run(*args)


def _live_with_inventory(box: Box, sha: str) -> None:
    box.live_on(sha)
    manifest = box.app / "current" / "release-manifest.json"
    manifest.write_text(json.dumps({"commit": sha, "migrations": _LIVE_MIGRATIONS}))


def test_a_destructive_release_is_built_and_held_not_switched(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _commit_with_lint(box)
    _live_with_inventory(box, box.c[0])
    box.promote(target)

    rc, out = _run(box, migrations=_DESTRUCTIVE, monkeypatch=monkeypatch)

    assert rc == 0, out  # a hold is a decision, not a failure
    assert "HOLD" in out and "postgres/0002_b.sql (drop-column)" in out
    assert f"release {target}" in box.host()
    assert "switch " not in box.host()
    assert box.state() == f"{target} held"
    assert box.live() == box.c[0]


def test_a_held_release_waits_without_rebuilding(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _commit_with_lint(box)
    _live_with_inventory(box, box.c[0])
    box.promote(target)
    _run(box, migrations=_DESTRUCTIVE, monkeypatch=monkeypatch)
    box.log.write_text("")

    rc, out = _run(box, migrations=_DESTRUCTIVE, monkeypatch=monkeypatch)

    assert rc == 0, out
    assert "is HELD" in out and "--approve-destructive" in out
    assert "release " not in box.host() and "switch " not in box.host()


def test_approving_ships_the_held_release(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _commit_with_lint(box)
    _live_with_inventory(box, box.c[0])
    box.promote(target)
    _run(box, migrations=_DESTRUCTIVE, monkeypatch=monkeypatch)

    rc, out = _run(
        box,
        "--approve-destructive",
        target,
        migrations=_DESTRUCTIVE,
        monkeypatch=monkeypatch,
    )

    assert rc == 0, out
    assert "Reusing release" in out  # built once, while it was held
    assert box.live() == target
    assert box.state() == f"{target} done"
    assert "disable --now ghsci-deploy.timer" not in box.host()


def test_an_approval_does_not_carry_over_to_a_newer_commit(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _commit_with_lint(box)
    _live_with_inventory(box, box.c[0])
    box.promote(held)
    _run(box, migrations=_DESTRUCTIVE, monkeypatch=monkeypatch)
    _git(box.upstream, "commit", "-q", "--allow-empty", "-m", "newer")
    newer = _git(box.upstream, "rev-parse", "HEAD")
    box.promote(newer)
    box.log.write_text("")

    rc, out = _run(
        box,
        "--approve-destructive",
        held,
        migrations=_DESTRUCTIVE,
        monkeypatch=monkeypatch,
    )

    assert rc == 1
    assert f"you approved {held}, but the target is {newer}" in out
    assert "release " not in box.host() and "switch " not in box.host()
    assert box.live() == box.c[0]


def test_an_additive_release_with_new_migrations_ships_without_a_hold(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _commit_with_lint(box)
    _live_with_inventory(box, box.c[0])
    box.promote(target)

    rc, out = _run(box, migrations=_ADDITIVE, monkeypatch=monkeypatch)

    assert rc == 0, out
    assert "HOLD" not in out
    assert box.live() == target


def test_a_person_deploying_a_destructive_commit_by_hand_is_told_it_did_not_ship(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _commit_with_lint(box)
    _live_with_inventory(box, box.c[0])

    rc, out = _run(box, target, migrations=_DESTRUCTIVE, monkeypatch=monkeypatch)

    assert rc == 1
    assert f"--approve-destructive {target}" in out
    assert box.live() == box.c[0]

    rc, out = _run(
        box,
        target,
        "--approve-destructive",
        target,
        migrations=_DESTRUCTIVE,
        monkeypatch=monkeypatch,
    )

    assert rc == 0, out
    assert box.live() == target


def test_pruning_ignores_names_that_are_not_release_ids(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service user can create any name in `releases/`. One with a newline read
    as an empty line, and `rm -rf releases/` would have removed every release."""
    box.live_on(box.c[0])
    box.promote(box.c[2])
    for name in ("\n\n", "0 x", "1"):
        (box.app / "releases" / name).mkdir()

    monkeypatch.setenv("GHSCI_KEEP_RELEASES", "1")
    rc, out = box.run()

    assert rc == 0, out
    left = {path.name for path in (box.app / "releases").iterdir()}
    assert {"\n\n", "0 x", "live"} <= left and "1" not in left


def test_recovery_hold_precedes_interrupted_switch_cleanup(box: Box) -> None:
    box.live_on(box.c[0])
    box.promote(box.c[2])
    for name in (".switch-in-progress", ".apply-blocked", ".recovery-required"):
        (box.app / name).touch()

    rc, out = box.run()

    assert rc != 0 and ".recovery-required" in out
    assert box.live() == box.c[0]
    assert (box.app / ".apply-blocked").exists()
    assert "systemctl" not in box.host()
