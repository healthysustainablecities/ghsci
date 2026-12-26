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

# The release venv's python, as switch.sh uses it: the hash re-check (a heredoc
# on stdin), the asset tool and the .env migration succeed; manifest field reads
# (`-c`) run for real, so the script reads exactly what the manifest says.
_VENV_PYTHON = """#!/usr/bin/env bash
case "$*" in
  *frontend_assets*|*migrate_host_env.py*) exit 0 ;;
esac
if [ "$1" = "-" ]; then cat >/dev/null; exit 0; fi
exec python3 "$@"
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
live="$(basename "$(readlink "$APP/current")")"
case "$url" in
  */api/v1/system/admission) body='{"blocked":true,"shared_lease_count":0}' ;;
  */api/v1/health)
    if [ "$live" = "${FAIL_HEALTH_FOR:-}" ]; then exit 22; fi
    body="{\\"status\\":\\"ok\\",\\"code_version\\":\\"$live-version\\"}" ;;
  */api/v1/ready) body='{}' ;;
  *) body="$(cat "$APP/releases/$live/web/build/index.html")" ;;
esac
if [ -n "$out" ]; then printf '%s' "$body" > "$out"; else printf '%s' "$body"; fi
if [ -n "$w" ]; then printf '200'; fi
"""

_STUBS = {
    "sudo": '#!/usr/bin/env bash\nexec "$@"\n',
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


def _release(app: Path, name: str, nginx_conf: str) -> None:
    root = app / "releases" / name
    units = root / "source" / "deploy" / "systemd"
    units.mkdir(parents=True)
    (units / "ghsci-api.service").write_text(f"# {name} api unit\n")
    (units / "ghsci-watchdog.timer").write_text(f"# {name} watchdog timer\n")
    (units / "ghsci-watchdog.sh").write_text("#!/usr/bin/env bash\n")
    (root / "source" / "deploy" / "nginx").mkdir(parents=True)
    (root / "source" / "deploy" / "nginx" / "ghsci-app.conf").write_text(nginx_conf)
    build = root / "web" / "build"
    build.mkdir(parents=True)
    index = f'<script src="/_app/immutable/entry/start.{name}.js"></script>'
    (build / "index.html").write_text(index)
    (root / "release-manifest.json").write_text(
        json.dumps(
            {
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


def _switch(
    tmp_path: Path,
    *,
    new_nginx: str = "server_tokens off; # new\n",
    fail_health_for: str = "",
    nginx_t_rc: int = 0,
    new_destructive: bool = False,
    fail_public: bool = False,
    rollback_to: str | None = None,
    live_destructive: bool = False,
    allow_destructive_rollback: bool = False,
    closed_release: bool = False,
) -> tuple[int, str, dict[str, Path]]:
    app = tmp_path / "app"
    _release(app, "old", "server_tokens off; # old\n")
    _release(app, "new", new_nginx)
    if new_destructive or live_destructive:
        brings, lacks = ("new", "old") if new_destructive else ("old", "new")
        for name, files, destructive in (
            (lacks, {}, {}),
            (
                brings,
                {"postgres/0099_x.sql": "h"},
                {"postgres/0099_x.sql": ["drop-table"]},
            ),
        ):
            manifest = app / "releases" / name / "release-manifest.json"
            doc = json.loads(manifest.read_text())
            doc["migrations"] = {"files": files, "destructive": destructive}
            manifest.write_text(json.dumps(doc))
    (app / "current").symlink_to(app / "releases" / "old")

    etc_systemd = tmp_path / "etc" / "systemd"
    etc_nginx = tmp_path / "etc" / "nginx"
    etc_systemd.mkdir(parents=True)
    etc_nginx.mkdir(parents=True)
    for unit in ("ghsci-api.service", "ghsci-watchdog.timer"):
        shutil.copy(app / "releases/old/source/deploy/systemd" / unit, etc_systemd)
    shutil.copy(app / "releases/old/source/deploy/nginx/ghsci-app.conf", etc_nginx)

    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, body in _STUBS.items():
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    if sys.platform == "darwin":
        (stubs / "mv").write_text(_DARWIN_MV)
        (stubs / "mv").chmod(0o755)

    if closed_release:  # as release.sh leaves one
        source = app / "releases" / "new" / "source" / "deploy"
        for path in (source, *source.rglob("*")):
            path.chmod(0o750 if path.is_dir() else 0o640)
    if rollback_to is not None:
        (app / ".previous-release").write_text(rollback_to)

    log = tmp_path / "host.log"
    proc = subprocess.run(
        ["bash", str(_SWITCH), "new" if rollback_to is None else "--rollback"],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            **os.environ,
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "APP": str(app),
            "LOG": str(log),
            "FAIL_HEALTH_FOR": fail_health_for,
            "FAIL_PUBLIC": "1" if fail_public else "",
            "NGINX_T_RC": str(nginx_t_rc),
            "GHSCI_APP_DIR": str(app),
            "GHSCI_DEPLOY_LOCK_HELD": "1",
            "GHSCI_SYSTEMD_DIR": str(etc_systemd),
            "GHSCI_NGINX_DIR": str(etc_nginx),
            "GHSCI_ASSET_STORE": str(tmp_path / "assets"),
            "GHSCI_AUTH_SENTINEL": str(tmp_path / "no-sentinel"),
            "GHSCI_ALLOW_DESTRUCTIVE_ROLLBACK": "1"
            if allow_destructive_rollback
            else "",
        },
    )
    paths = {"app": app, "systemd": etc_systemd, "nginx": etc_nginx, "log": log}
    return proc.returncode, proc.stdout + proc.stderr, paths


def _live(app: Path) -> str:
    return Path(os.readlink(app / "current")).name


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
    assert (p["app"] / ".previous-release").read_text().strip() == "old"
    assert (p["app"] / "deploy" / "systemd" / "ghsci-watchdog.sh").exists()
    assert not (p["app"] / ".apply-blocked").exists()
    assert not (p["app"] / ".switch-in-progress").exists()
    # A watchdog run already under way could restart the API mid-switch.
    assert "stop ghsci-watchdog.timer ghsci-watchdog.service" in host


def test_the_service_user_can_run_the_synced_deploy_scripts(tmp_path: Path) -> None:
    """The frontend monitor runs its script from there as the service user. Root
    owning a copy that kept the release's 0750 folders stopped it for a day."""
    rc, out, p = _switch(tmp_path, closed_release=True)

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


@pytest.mark.parametrize("record", ["../../tmp/x", "/tmp/x", ".."])
def test_a_rollback_record_that_is_not_a_release_id_is_refused(
    tmp_path: Path, record: str
) -> None:
    """Root runs the python of whatever this file names."""
    rc, out, p = _switch(tmp_path, rollback_to=record)

    assert rc != 0
    assert "does not hold a release id" in out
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
    assert after_start[:2] == ["stop ghsci-api", "mask --runtime ghsci-api"], host
    assert "restart ghsci-api" not in host


def test_a_destructive_release_that_comes_up_switches_as_usual(tmp_path: Path) -> None:
    rc, out, p = _switch(tmp_path, new_destructive=True)

    assert rc == 0, out
    assert _live(p["app"]) == "new"
    assert "mask" not in p["log"].read_text()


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
