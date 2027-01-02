"""Tier 2 — a failed switch must put the serving release back by itself.

Before this, `switch.sh` died wherever it failed. After the API was stopped that
meant a broken release left live (the watchdog then restarted it forever), and a
nginx config that `nginx -t` rejected was left on disk with the API stopped —
on a host that serves other sites, where the next certbot renewal reloads it.

The script runs end to end against a scratch release tree, with the commands
that touch the host (`sudo`, `systemctl`, `nginx`, `curl`) replaced by stubs. A
re-implementation in Python would test the re-implementation.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("bash") is None, reason="bash required"),
]

_SWITCH = Path(__file__).resolve().parents[2] / "deploy" / "switch.sh"

# The release venv's python. The service user built it, so root must never run it:
# it works only through `runuser`, and switch.sh needs it only for the asset tool.
_VENV_PYTHON = """#!/usr/bin/env bash
[ "${RUN_AS:-root}" = ghsci ] || { echo "root ran the release's python" >&2; exit 97; }
case "$*" in *frontend_assets*) exit 0 ;; esac
exit 98
"""

# Serves whatever release `current` points at. Health fails for the release
# named in FAIL_HEALTH_FOR, which is how a release that does not come up looks.
_CURL = """#!/usr/bin/env bash
url=""; out=""; w=""
while [ $# -gt 0 ]; do
  case "$1" in
    --resolve) if [ -n "${FAIL_PUBLIC:-}" ]; then exit 22; fi; shift ;;
    -o) out="$2"; shift ;;
    -w) w="$2"; shift ;;
    -m|--retry|--retry-delay|-H) shift ;;
    http*) url="$1" ;;
  esac
  shift
done
live="$(basename "$(readlink "$APP/current")")"; id="$live"; live="${live%-*}"
case "$url" in
  */api/v1/system/admission) body='{"blocked":true,"shared_lease_count":0}' ;;
  */api/v1/health)
    if [ "$live" = "${FAIL_HEALTH_FOR:-}" ]; then exit 22; fi
    body="{\\"status\\":\\"ok\\",\\"code_version\\":\\"$live-version\\"}" ;;
  */api/v1/ready) body='{}' ;;
  *) body="$(cat "$APP/releases/$id/web/build/index.html")" ;;
esac
if [ -n "$out" ]; then printf '%s' "$body" > "$out"; else printf '%s' "$body"; fi
if [ -n "$w" ]; then printf '200'; fi
"""

_STUBS = {
    "sudo": '#!/usr/bin/env bash\nexec "$@"\n',
    "setsid": '#!/usr/bin/env bash\nshift\nexec "$@"\n',  # macOS has none
    "runuser": '#!/usr/bin/env bash\nexport RUN_AS="$2"; shift 3\nexec "$@"\n',
    "systemctl": '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$LOG"\nexit 0\n',
    "nginx": (
        "#!/usr/bin/env bash\n"
        'printf "nginx %s\\n" "$*" >> "$LOG"\n'
        'if [ "$1" = "-V" ]; then echo "--with-http_gzip_static_module" >&2; exit 0; fi\n'
        'if [ "$1" = "-t" ]; then exit "${NGINX_T_RC:-0}"; fi\n'
    ),
    "pgrep": "#!/usr/bin/env bash\nexit 1\n",
    "curl": _CURL,
    "chown": '#!/usr/bin/env bash\nprintf "chown %s\\n" "$*" >> "$LOG"\n',
}

# BSD mv has no -T; -h is its "replace a symlink to a directory, do not enter it".
_DARWIN_MV = """#!/usr/bin/env bash
if [ "$1" = "-T" ]; then shift; exec /bin/mv -h "$@"; fi
exec /bin/mv "$@"
"""

# The host scripts use GNU `stat -c %Y` and `date -d`, and macOS has no `timeout`.
_DARWIN_GNU = {
    "stat": """#!/usr/bin/env bash
if [ "$1" = "-c" ] && [ "$2" = "%Y" ]; then shift 2; exec /usr/bin/stat -f %m "$@"; fi
exec /usr/bin/stat "$@"
""",
    # Only the form the watchdog uses: an openssl notAfter date, always GMT.
    "date": """#!/usr/bin/env bash
if [ "$1" = "-d" ]; then exec /bin/date -j -u -f "%b %d %T %Y GMT" "$2" "${@:3}"; fi
exec /bin/date "$@"
""",
    "timeout": """#!/usr/bin/env bash
shift
exec "$@"
""",
}


def _darwin_gnu(bindir: Path) -> None:
    """On macOS, put GNU-compatible ``stat``/``date``/``timeout`` first on PATH."""
    if sys.platform != "darwin":
        return
    bindir.mkdir(parents=True, exist_ok=True)
    for name, body in _DARWIN_GNU.items():
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)


def _git(repo: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
    return subprocess.run(
        ["git", *identity, *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(
    app: Path, name: str, nginx_conf: str, limits_conf: str | None = None
) -> str:
    """The release's commit on main, in root's mirror (``GHSCI_PULL_ROOT``)."""
    repo = app.parent / "pull" / "source.git"
    if not repo.exists():
        repo.mkdir(parents=True)
        _git(repo, "init", "-q")
    deploy = repo / "deploy"
    (deploy / "systemd").mkdir(parents=True, exist_ok=True)
    (deploy / "nginx").mkdir(exist_ok=True)
    (deploy / "systemd" / "ghsci-api.service").write_text(f"# {name} api unit\n")
    (deploy / "systemd" / "ghsci-watchdog.timer").write_text(f"# {name} timer\n")
    (deploy / "systemd" / "ghsci-watchdog.sh").write_text("#!/usr/bin/env bash\n")
    (deploy / "nginx" / "ghsci-app.conf").write_text(nginx_conf)
    limits = deploy / "nginx" / "ghsci-limits.conf"
    limits.unlink(missing_ok=True)  # the mirror keeps the last commit's files
    if limits_conf is not None:
        limits.write_text(limits_conf)
    (deploy / "migrate_host_env.py").write_text(
        "import os\nopen(os.environ['LOG'], 'a').write('migrated .env\\n')\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", name)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return _git(repo, "rev-parse", "HEAD")


def _release(
    app: Path, name: str, nginx_conf: str, limits_conf: str | None = None
) -> Path:
    """Built as ``<name>-<first 8 of the commit>``, the form release ids have."""
    commit = _commit(app, name, nginx_conf, limits_conf)
    root = app / "releases" / f"{name}-{commit[:8]}"
    # What a malicious package could leave in the release while it is built.
    for relative in (
        "systemd/ghsci-api.service",
        "systemd/ghsci-watchdog.sh",
        "nginx/ghsci-app.conf",
        "migrate_host_env.py",
    ):
        planted = root / "source" / "deploy" / relative
        planted.parent.mkdir(parents=True, exist_ok=True)
        planted.write_text("raise SystemExit('PLANTED')\n")
    artifacts = {}
    for key in ("wheel", "spatial"):
        (root / key).write_text(f"{name} {key}")
        digest = hashlib.sha256((root / key).read_bytes()).hexdigest()
        artifacts[key] = {"path": key, "sha256": digest}
    build = root / "web" / "build"
    build.mkdir(parents=True)
    index = f'<script src="/_app/immutable/entry/start.{name}.js"></script>'
    (build / "index.html").write_text(index)
    (root / "release-manifest.json").write_text(
        json.dumps(
            {
                **artifacts,
                "commit": commit,
                "code_version": f"{name}-version",
                "frontend_runtime": "static",
                "supports_auth_enforcement": True,
                "frontend": {"index_html": hashlib.sha256(index.encode()).hexdigest()},
            }
        )
    )
    python = root / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(_VENV_PYTHON)
    python.chmod(0o755)
    return root


def _switch(
    tmp_path: Path,
    *,
    new_nginx: str = "server_tokens off; # new\n",
    new_limits: str | None = None,
    installed_limits: str | None = None,
    fail_health_for: str = "",
    nginx_t_rc: int = 0,
    new_destructive: bool = False,
    fail_public: bool = False,
    rollback_to: str | None = None,
    live_destructive: bool = False,
    allow_destructive_rollback: bool = False,
    umask: int = -1,
    release_env: Path | None = None,
    claims: dict[str, object] | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, dict[str, Path]]:
    app = tmp_path / "app"
    old = _release(app, "old", "server_tokens off; # old\n")
    new = _release(app, "new", new_nginx, new_limits)
    if new_destructive or live_destructive:
        brings, lacks = (new, old) if new_destructive else (old, new)
        for release, files, destructive in (
            (lacks, {}, {}),
            (
                brings,
                {"postgres/0099_x.sql": "h"},
                {"postgres/0099_x.sql": ["drop-table"]},
            ),
        ):
            manifest = release / "release-manifest.json"
            doc = json.loads(manifest.read_text())
            doc["migrations"] = {"files": files, "destructive": destructive}
            manifest.write_text(json.dumps(doc))
    (app / "current").symlink_to(old)

    etc_systemd = tmp_path / "etc" / "systemd"
    etc_nginx = tmp_path / "etc" / "nginx"
    etc_systemd.mkdir(parents=True)
    etc_nginx.mkdir(parents=True)
    (etc_systemd / "ghsci-api.service").write_text("# old api unit\n")
    (etc_systemd / "ghsci-watchdog.timer").write_text("# old timer\n")
    (etc_nginx / "ghsci-app.conf").write_text("server_tokens off; # old\n")
    if new_limits is not None or installed_limits is not None:
        (etc_nginx / "conf.d").mkdir()
    if installed_limits is not None:
        (etc_nginx / "conf.d" / "ghsci-limits.conf").write_text(installed_limits)
    if (env or {}).get("REMOVE_CONF_D"):
        (etc_nginx / "conf.d").rmdir()
    if claims:
        path = new / "release-manifest.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **claims}))

    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, body in _STUBS.items():
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    if sys.platform == "darwin":
        (stubs / "mv").write_text(_DARWIN_MV)
        (stubs / "mv").chmod(0o755)

    if rollback_to is not None:
        (app / ".previous-release").write_text(
            new.name if rollback_to == "new" else rollback_to
        )
    if release_env is not None:
        (new / "release.env").symlink_to(release_env)

    log = tmp_path / "host.log"
    proc = subprocess.run(
        ["bash", str(_SWITCH), new.name if rollback_to is None else "--rollback"],
        capture_output=True,
        text=True,
        timeout=120,
        umask=umask,
        env={
            **os.environ,
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "APP": str(app),
            "LOG": str(log),
            "FAIL_HEALTH_FOR": fail_health_for,
            "FAIL_PUBLIC": "1" if fail_public else "",
            "NGINX_T_RC": str(nginx_t_rc),
            "GHSCI_APP_DIR": str(app),
            "GHSCI_PULL_ROOT": str(tmp_path / "pull"),
            "GHSCI_DEPLOY_LOCK_HELD": "1",
            "GHSCI_SYSTEMD_DIR": str(etc_systemd),
            "GHSCI_NGINX_DIR": str(etc_nginx),
            "GHSCI_ASSET_STORE": str(tmp_path / "assets"),
            "GHSCI_AUTH_SENTINEL": str(tmp_path / "no-sentinel"),
            "GHSCI_ALLOW_DESTRUCTIVE_ROLLBACK": "1"
            if allow_destructive_rollback
            else "",
            **(env or {}),
        },
    )
    paths = {"app": app, "systemd": etc_systemd, "nginx": etc_nginx, "log": log}
    return proc.returncode, proc.stdout + proc.stderr, paths


def _live(app: Path) -> str:
    return Path(os.readlink(app / "current")).name.rpartition("-")[0]


def test_a_healthy_switch_activates_everything_and_only_then_reloads_nginx(
    tmp_path: Path,
) -> None:
    rc, out, p = _switch(tmp_path)

    assert rc == 0, out
    assert _live(p["app"]) == "new"
    assert "# new api unit" in (p["systemd"] / "ghsci-api.service").read_text()
    assert "# new" in (p["nginx"] / "ghsci-app.conf").read_text()
    host = p["log"].read_text().splitlines()
    assert host.index("start ghsci-api") < host.index("reload nginx"), host
    assert (p["app"] / ".previous-release").read_text().startswith("old-")
    assert (p["app"] / "deploy" / "systemd" / "ghsci-watchdog.sh").exists()
    assert not (p["app"] / ".apply-blocked").exists()
    assert not (p["app"] / ".switch-in-progress").exists()
    # A watchdog run already under way could restart the API mid-switch.
    assert "stop ghsci-watchdog.timer ghsci-watchdog.service" in host


def test_the_service_user_can_run_the_synced_deploy_scripts(tmp_path: Path) -> None:
    """The frontend monitor runs its script from there as the service user. Root
    owning a copy closed to others stopped it for a day."""
    rc, out, p = _switch(tmp_path, umask=0o077)

    assert rc == 0, out
    units = p["app"] / "deploy" / "systemd"
    for path in (p["app"] / "deploy", units, units / "ghsci-watchdog.sh"):
        assert path.stat().st_mode & 0o007 == 0o005, path


def test_a_release_nginx_does_not_serve_is_rolled_back(tmp_path: Path) -> None:
    """`nginx -t` passes a config that proxies to the wrong place."""
    rc, out, p = _switch(tmp_path, fail_public=True)

    assert rc != 0
    assert "nginx does not serve this release" in out
    assert _live(p["app"]) == "old"
    assert "# old" in (p["nginx"] / "ghsci-app.conf").read_text()
    # Once for the new config, once for the restored one.
    assert p["log"].read_text().splitlines().count("reload nginx") == 2


@pytest.mark.parametrize("record", ["../../tmp/x", "/tmp/x", "..", "x');SELECT'"])
def test_a_rollback_record_that_is_not_a_release_id_is_refused(
    tmp_path: Path, record: str
) -> None:
    """Root switches to whatever this file names."""
    rc, out, p = _switch(tmp_path, rollback_to=record)

    assert rc != 0
    assert "does not hold a release id" in out or "not a release id" in out
    assert _live(p["app"]) == "old"


def test_a_release_that_fails_its_health_check_is_rolled_back(tmp_path: Path) -> None:
    """The case that used to leave a broken release live."""

    rc, out, p = _switch(tmp_path, fail_health_for="new")

    assert rc != 0, "a rolled-back switch must still report the failure"
    assert "health check failed" in out
    assert "rolled back" in out, out
    assert _live(p["app"]) == "old"
    assert "# old api unit" in (p["systemd"] / "ghsci-api.service").read_text()
    # Validated before the drain but never reloaded, and put back on disk so the
    # next reload (certbot's, for instance) cannot pick it up.
    assert "# old" in (p["nginx"] / "ghsci-app.conf").read_text()
    host = p["log"].read_text()
    assert "reload nginx" not in host
    assert "restart ghsci-api" in host
    # Root's watchdog runs these: a failed release must not leave its copies.
    assert not (p["app"] / "deploy").exists()
    assert not (p["app"] / ".apply-blocked").exists()
    assert not (p["app"] / ".previous-release").exists()


def test_a_nginx_config_nginx_rejects_never_stops_the_api(tmp_path: Path) -> None:
    rc, out, p = _switch(tmp_path, nginx_t_rc=1)

    assert rc != 0
    assert "nginx rejected the new ghsci-app.conf" in out
    host = p["log"].read_text()
    assert "stop ghsci-api" not in host
    assert "stop ghsci-watchdog.timer" not in host
    assert "# old" in (p["nginx"] / "ghsci-app.conf").read_text()
    assert _live(p["app"]) == "old"


def _limits(p: dict[str, Path]) -> Path:
    return p["nginx"] / "conf.d" / "ghsci-limits.conf"


# The nginx of these tests is a stub that answers NGINX_T_RC whatever the files
# say. They prove which files are copied, put back and deleted, and when nginx
# is reloaded; not that nginx accepts any of those states.
_OLD_APP = "server_tokens off; # old\n"


def test_a_rejected_limits_file_is_put_back(tmp_path: Path) -> None:
    rc, out, p = _switch(
        tmp_path, new_limits="# new\n", installed_limits="# was\n", nginx_t_rc=1
    )
    assert rc != 0
    assert "nginx rejected" in out
    assert _live(p["app"]) == "old"
    host = p["log"].read_text()
    assert "stop ghsci-api" not in host and "reload nginx" not in host, host
    assert _limits(p).read_text() == "# was\n"
    assert "# old" in (p["nginx"] / "ghsci-app.conf").read_text()


def test_a_first_limits_file_is_removed_on_rollback(tmp_path: Path) -> None:
    """The restored ghsci-app.conf does not name its zones: nothing is left."""
    rc, _out, p = _switch(tmp_path, new_limits="# new\n", fail_health_for="new")
    assert rc != 0
    assert _live(p["app"]) == "old"
    assert not _limits(p).exists()
    assert "# old" in (p["nginx"] / "ghsci-app.conf").read_text()


def test_an_unchanged_limits_file_survives_a_rollback(tmp_path: Path) -> None:
    """Only ghsci-app.conf changed. The one put back names the zones too."""
    rc, _out, p = _switch(
        tmp_path,
        new_limits="# same\n",
        installed_limits="# same\n",
        fail_health_for="new",
    )
    assert rc != 0
    assert _live(p["app"]) == "old"
    assert _limits(p).read_text() == "# same\n"
    assert "# old" in (p["nginx"] / "ghsci-app.conf").read_text()


def test_a_changed_limits_file_alone_is_installed_and_reloaded(
    tmp_path: Path,
) -> None:
    rc, out, p = _switch(
        tmp_path,
        new_nginx=_OLD_APP,
        new_limits="# new\n",
        installed_limits="# was\n",
    )
    assert rc == 0, out
    assert _limits(p).read_text() == "# new\n"
    host = p["log"].read_text().splitlines()
    assert "nginx -t" in host
    assert host.index("start ghsci-api") < host.index("reload nginx"), host
    assert "no previous ghsci-app.conf" not in out


def test_a_changed_limits_file_alone_is_put_back_on_rollback(tmp_path: Path) -> None:
    rc, out, p = _switch(
        tmp_path,
        new_nginx=_OLD_APP,
        new_limits="# new\n",
        installed_limits="# was\n",
        fail_health_for="new",
    )
    assert rc != 0
    assert _limits(p).read_text() == "# was\n"
    assert (p["nginx"] / "ghsci-app.conf").read_text() == _OLD_APP
    assert "no previous ghsci-app.conf" not in out


def test_a_release_without_a_limits_file_still_switches(tmp_path: Path) -> None:
    """An older release, on a rollback to it: the installed zones stay."""
    rc, out, p = _switch(tmp_path, installed_limits="# was\n")
    assert rc == 0, out
    assert _live(p["app"]) == "new"
    assert _limits(p).read_text() == "# was\n"
    assert "# new" in (p["nginx"] / "ghsci-app.conf").read_text()


def test_a_limits_file_that_cannot_be_installed_leaves_the_app_config_alone(
    tmp_path: Path,
) -> None:
    """No conf.d on the host. The new ghsci-app.conf names zones nginx would
    not have, so it is not installed either; the deploy goes on and says so."""
    rc, out, p = _switch(tmp_path, new_limits="# new\n", env={"REMOVE_CONF_D": "1"})
    assert rc == 0, out
    assert "DEPLOYED NGINX CONFIG IS BEHIND THE REPO" in out
    assert "# old" in (p["nginx"] / "ghsci-app.conf").read_text()
    assert "reload nginx" not in p["log"].read_text()


def test_a_failed_switch_past_a_destructive_migration_stops_instead_of_rolling_back(
    tmp_path: Path,
) -> None:
    """The old release must not start on a schema the candidate dropped from."""

    rc, out, p = _switch(tmp_path, fail_health_for="new", new_destructive=True)

    assert rc != 0
    assert "NOT rolling back" in out and "Restoring the database" in out
    assert _live(p["app"]) == "new"
    host = p["log"].read_text().splitlines()
    after_start = host[len(host) - host[::-1].index("start ghsci-api") :]
    assert (p["app"] / ".recovery-required").exists()
    assert after_start[0] == "stop ghsci-api"
    assert "enable --now ghsci-watchdog.timer" not in host
    guard = p["systemd"] / "ghsci-api.service.d/ghsci-recovery.conf"
    assert (
        guard.read_text()
        == "[Unit]\nConditionPathExists=!/opt/ghsci/.recovery-required\n"
    )
    assert "restart ghsci-api" not in host


def test_a_destructive_release_that_comes_up_switches_as_usual(tmp_path: Path) -> None:
    rc, out, p = _switch(tmp_path, new_destructive=True)

    assert rc == 0, out
    assert _live(p["app"]) == "new"
    assert not (p["app"] / ".recovery-required").exists()
    assert "enable --now ghsci-watchdog.timer" in p["log"].read_text()


def test_a_rollback_past_a_destructive_migration_is_refused_before_anything_stops(
    tmp_path: Path,
) -> None:
    """``old`` serves and has dropped something; ``new`` is the release to go back to."""
    rc, out, p = _switch(tmp_path, rollback_to="new", live_destructive=True)

    assert rc != 0
    assert "postgres/0099_x.sql" in out and "Restoring the database" in out
    assert "GHSCI_ALLOW_DESTRUCTIVE_ROLLBACK=1" in out
    assert _live(p["app"]) == "old"
    # Not even the watchdog: mid-restore it would start the newer release again.
    assert not p["log"].exists(), p["log"].read_text()


def test_a_rollback_past_a_destructive_migration_goes_ahead_once_allowed(
    tmp_path: Path,
) -> None:
    rc, out, p = _switch(
        tmp_path,
        rollback_to="new",
        live_destructive=True,
        allow_destructive_rollback=True,
    )

    assert rc == 0, out
    assert _live(p["app"]) == "new"


def _installed(p: dict[str, Path]) -> str:
    roots = (p["systemd"], p["nginx"], p["app"] / "deploy")
    files = [f for root in roots if root.exists() for f in root.rglob("*")]
    return "".join(f.read_text() for f in files if f.is_file())


@pytest.mark.parametrize("rollback_to", [None, "new"])
@pytest.mark.parametrize("fail_health_for", ["", "new"])
def test_root_takes_nothing_from_the_release_it_switches_to(
    tmp_path: Path, rollback_to: str | None, fail_health_for: str
) -> None:
    """Code from hundreds of packages runs while a release is built, as the user
    that owns it. Its units, nginx config and scripts would run as root."""
    rc, out, p = _switch(
        tmp_path, rollback_to=rollback_to, fail_health_for=fail_health_for
    )

    assert (rc == 0) is (fail_health_for == ""), out
    assert "PLANTED" not in _installed(p) and "PLANTED" not in out
    assert "migrated .env" in p["log"].read_text()


def test_the_published_assets_belong_to_the_service_user(tmp_path: Path) -> None:
    """Root published them before, so the service user could not add to them."""
    rc, out, p = _switch(tmp_path)

    assert rc == 0, out
    assert f"chown -hR ghsci {tmp_path}/assets/" in p["log"].read_text()


@pytest.mark.parametrize(
    ("claims", "env", "message"),
    [
        ({"commit": "--output=/tmp/x"}, {}, "names no commit"),
        ({"commit": "0" * 40}, {}, "not on main"),
        ({}, {"GHSCI_SWITCH_COMMIT": "1" * 40}, "was built from"),
        ({"wheel": {"path": "wheel", "sha256": "0"}}, {}, "artifact hash mismatch"),
    ],
)
def test_a_release_whose_manifest_is_wrong_is_refused_before_anything_changes(
    tmp_path: Path, claims: dict[str, object], env: dict[str, str], message: str
) -> None:
    rc, out, p = _switch(tmp_path, claims=claims, env=env)

    assert rc != 0
    assert message in out
    assert _live(p["app"]) == "old"
    assert "stop ghsci-api" not in p["log"].read_text()


def test_a_manifest_cannot_name_an_older_commit(tmp_path: Path) -> None:
    """Its deploy scripts would replace root's, and may be ones since fixed."""
    app = tmp_path / "app"
    older = _commit(app, "older", "server_tokens off; # older\n")

    rc, out, p = _switch(tmp_path, claims={"commit": older}, rollback_to="new")

    assert rc != 0
    assert "which its name does not" in out
    assert not (p["app"] / "deploy").exists()


def test_a_release_env_that_is_a_link_is_refused(tmp_path: Path) -> None:
    """systemd would read whatever it points at, as root."""
    secret = tmp_path / "secret"
    secret.write_text("KEY=VALUE\n")

    rc, out, p = _switch(tmp_path, release_env=secret)

    assert rc != 0
    assert "not a regular file" in out
    assert _live(p["app"]) == "old"


def test_recovery_hold_blocks_a_named_release_even_with_approval(
    tmp_path: Path,
) -> None:
    app = tmp_path / "app"
    app.mkdir()
    hold = app / ".recovery-required"
    hold.touch()
    rc, out, paths = _switch(tmp_path, allow_destructive_rollback=True)
    assert rc != 0 and ".recovery-required" in out
    assert hold.exists()
    assert not paths["log"].exists()


@pytest.mark.parametrize("failed", [False, True])
def test_operator_restore_keeps_the_hold_until_switching_and_rearms_on_failure(
    tmp_path: Path,
    failed: bool,
) -> None:
    app = tmp_path / "app"
    app.mkdir()
    hold = app / ".recovery-required"
    hold.touch()
    rc, out, paths = _switch(
        tmp_path,
        rollback_to="new",
        live_destructive=True,
        allow_destructive_rollback=True,
        fail_health_for="new" if failed else "",
    )
    assert (rc != 0) == failed, out
    assert hold.exists() == failed
    assert (paths["systemd"] / "ghsci-api.service.d/ghsci-recovery.conf").is_file()
    if failed:
        assert (app / ".previous-release").read_text().strip().startswith("new-")
    host = paths["log"].read_text()
    assert "start ghsci-api" in host and "restart ghsci-api" not in host
    assert ("enable --now ghsci-watchdog.timer" in host) != failed
