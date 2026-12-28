"""Tier 2 — alerting: the dead man's switch, its routing, and what pages.

Nothing on the GHSCI box can report the box being down, so the watchdog pings
a healthchecks.io-compatible endpoint and the endpoint raises the alert when
the pings stop. These tests stand a real HTTP server in for the endpoint and
run the real scripts against it: ``ghsci-heartbeat.sh`` itself, the watchdog's
heartbeats and host conditions (disk, memory pressure, the TLS certificate, a
database not ready for fifteen minutes), the frontend monitor, the probe for a
second host, and the keepalive ``switch.sh`` runs while the watchdog is paused.

Host facts come from stubs (``df``, ``openssl``) and fixture files
(``/proc/meminfo``, ``/proc/pressure/memory``), never from the machine running
the tests.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.unit.test_switch_rolls_back import _darwin_gnu

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("curl") is None, reason="curl required"),
]

_DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
_HEARTBEAT = _DEPLOY / "systemd" / "ghsci-heartbeat.sh"
_WATCHDOG = _DEPLOY / "systemd" / "ghsci-watchdog.sh"
_MONITOR = _DEPLOY / "systemd" / "ghsci-frontend-monitor.sh"
_PROBE = _DEPLOY / "external-probe.sh"
_CURL = shutil.which("curl") or "/usr/bin/curl"


class Endpoint:
    """A recording HTTP server: the heartbeat endpoint, and a fake GHSCI."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, str]] = []
        self.responses: dict[str, tuple[int, str, str]] = {}
        endpoint = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode() if length else ""
                endpoint.requests.append((self.command, self.path, body))
                status, kind, text = endpoint.responses.get(
                    self.path, (200, "text/plain", "OK")
                )
                payload = text.encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_HEAD = _answer

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def pings(self, prefix: str) -> list[tuple[str, str]]:
        return [(p, b) for m, p, b in self.requests if p.startswith(prefix)]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def endpoint() -> Iterator[Endpoint]:
    server = Endpoint()
    yield server
    server.close()


def _stub(directory: Path, name: str, body: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text("#!/usr/bin/env bash\n" + body)
    (directory / name).chmod(0o755)


def _env(tmp_path: Path, bindir: Path, **extra: str) -> dict[str, str]:
    return {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "GHSCI_OPS_ENV": str(tmp_path / "no-ops.env"),
        "GHSCI_HEARTBEAT_STATE_DIR": str(tmp_path / "heartbeat-state"),
        **extra,
    }


# --- ghsci-heartbeat.sh ---------------------------------------------------------------


def _heartbeat(tmp_path: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
    bindir = tmp_path / "bin"
    _stub(bindir, "logger", f'echo "$*" >> "{tmp_path}/logger"\n')
    return subprocess.run(
        ["bash", str(_HEARTBEAT), *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=_env(tmp_path, bindir, **env),
    )


def _logged(tmp_path: Path) -> str:
    path = tmp_path / "logger"
    return path.read_text() if path.exists() else ""


def test_without_a_url_the_heartbeat_does_nothing(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    for kind in ("ok", "fail"):
        proc = _heartbeat(tmp_path, kind, "liveness", "hello")
        assert proc.returncode == 0
    assert endpoint.requests == []
    assert _logged(tmp_path) == ""
    assert _heartbeat(tmp_path, "configured", "liveness").returncode == 1


def test_ok_pings_the_url_and_fail_pings_url_fail(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    url = f"{endpoint.base}/live-uuid"
    assert (
        _heartbeat(
            tmp_path, "configured", "liveness", GHSCI_HEARTBEAT_URL=url
        ).returncode
        == 0
    )
    _heartbeat(tmp_path, "ok", "liveness", "all good", GHSCI_HEARTBEAT_URL=url)
    _heartbeat(tmp_path, "fail", "liveness", "API wedged", GHSCI_HEARTBEAT_URL=url)
    assert [(m, p) for m, p, _ in endpoint.requests] == [
        ("POST", "/live-uuid"),
        ("POST", "/live-uuid/fail"),
    ]
    assert endpoint.requests[0][2].startswith("all good\n")
    assert endpoint.requests[1][2].startswith("API wedged\n")


def test_an_unchanged_state_is_rate_limited_and_a_change_is_sent_at_once(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    url = f"{endpoint.base}/rl"
    for _ in range(3):
        _heartbeat(tmp_path, "ok", "liveness", GHSCI_HEARTBEAT_URL=url)
    assert len(endpoint.requests) == 1, "three ticks inside a minute: one ping"
    _heartbeat(tmp_path, "fail", "liveness", GHSCI_HEARTBEAT_URL=url)
    _heartbeat(tmp_path, "fail", "liveness", GHSCI_HEARTBEAT_URL=url)
    assert [p for _, p, _ in endpoint.requests] == ["/rl", "/rl/fail"]
    _heartbeat(tmp_path, "ok", "liveness", GHSCI_HEARTBEAT_URL=url)
    assert endpoint.requests[-1][1] == "/rl", "recovery is news too"
    _heartbeat(
        tmp_path,
        "ok",
        "liveness",
        GHSCI_HEARTBEAT_URL=url,
        GHSCI_HEARTBEAT_INTERVAL_S="0",
    )
    assert len(endpoint.requests) == 4


def test_an_unreachable_endpoint_never_fails_the_caller(tmp_path: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        dead = f"http://127.0.0.1:{sock.getsockname()[1]}/x"  # nothing listens
    for _ in range(2):
        proc = _heartbeat(
            tmp_path,
            "fail",
            "liveness",
            GHSCI_HEARTBEAT_URL=dead,
            GHSCI_HEARTBEAT_INTERVAL_S="0",
        )
        assert proc.returncode == 0
    assert _logged(tmp_path).count("could not reach the liveness heartbeat") == 1


def test_the_url_can_come_from_the_ops_env_file(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    ops_env = tmp_path / "ops.env"
    ops_env.write_text(
        f'# alerting\nexport GHSCI_OPS_HEARTBEAT_URL="{endpoint.base}/ops"\n'
    )
    _heartbeat(tmp_path, "ok", "ops", "fine", GHSCI_OPS_ENV=str(ops_env))
    assert [p for _, p, _ in endpoint.requests] == ["/ops"]


def test_a_url_that_is_not_http_is_ignored(tmp_path: Path, endpoint: Endpoint) -> None:
    proc = _heartbeat(
        tmp_path, "configured", "liveness", GHSCI_HEARTBEAT_URL="file:///etc/passwd"
    )
    assert proc.returncode == 1
    assert endpoint.requests == []


# --- the watchdog ----------------------------------------------------------------------


class Watchdog:
    """ghsci-watchdog.sh with the API, systemd and the host's facts stubbed."""

    def __init__(self, tmp: Path, endpoint: Endpoint) -> None:
        self.tmp = tmp
        self.endpoint = endpoint
        self.bin = tmp / "bin"
        _darwin_gnu(self.bin)
        self.calls = tmp / "calls"
        self.calls.mkdir(parents=True)
        # Real curl for the heartbeat endpoint, canned answers for the API.
        _stub(
            self.bin,
            "curl",
            'for a in "$@"; do last="$a"; done\n'
            f'case "$last" in {endpoint.base}/*) exec "{_CURL}" "$@" ;; esac\n'
            'case "$last" in *health) exit "${HEALTH_RC:-0}" ;; *ready) exit "${READY_RC:-0}" ;; esac\n'
            "exit 7\n",
        )
        # Like a box before the multi-user cutover: the identity snapshot
        # timer is off, so its freshness is not judged.
        _stub(
            self.bin,
            "systemctl",
            f'echo "$*" >> "{self.calls}/systemctl"\n'
            'case "$*" in is-enabled*) exit 1 ;; esac\nexit 0\n',
        )
        _stub(self.bin, "logger", f'echo "$*" >> "{self.calls}/logger"\n')
        _stub(
            self.bin,
            "df",
            'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
            'echo "/dev/vdb 1000000 900000 ${DF_AVAIL_KB:-104857600} ${DF_PCT:-40}% /x"\n',
        )
        _stub(
            self.bin,
            "openssl",
            f'echo "$1" >> "{self.calls}/openssl"\n'
            'if [ "$1" = x509 ]; then echo "notAfter=$NOT_AFTER"; fi\n',
        )
        self.meminfo = tmp / "meminfo"
        self.psi = tmp / "psi"
        self.memory(total_kb=64 * 1048576, available_kb=40 * 1048576)
        self.pressure(full_avg60="0.00")

    def memory(self, *, total_kb: int, available_kb: int) -> None:
        self.meminfo.write_text(
            f"MemTotal: {total_kb} kB\nMemFree: 1 kB\nMemAvailable: {available_kb} kB\n"
        )

    def pressure(self, *, full_avg60: str) -> None:
        self.psi.write_text(
            "some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"
            f"full avg10=0.00 avg60={full_avg60} avg300=0.00 total=0\n"
        )

    def run(self, **env: str) -> None:
        defaults = {
            "GHSCI_WATCHDOG_RETRIES": "1",
            "GHSCI_WATCHDOG_GAP": "0",
            "GHSCI_WATCHDOG_STATE_DIR": str(self.tmp / "watchdog-state"),
            "GHSCI_HEARTBEAT": str(_HEARTBEAT),
            # Backups are configured and fresh here: tests of their own elsewhere.
            "GHSCI_BACKUP_ENV": str(self.tmp / "absent-backup.env"),
            "GHSCI_WATCHDOG_WARN_EVERY_S": "0",
            "GHSCI_WATCHDOG_DISKS": f"{self.tmp}:70:85",
            "GHSCI_WATCHDOG_MEMINFO": str(self.meminfo),
            "GHSCI_WATCHDOG_PSI_MEMORY": str(self.psi),
            "GHSCI_WATCHDOG_TLS_HOST": "none",
        }
        proc = subprocess.run(
            ["bash", str(_WATCHDOG)],
            capture_output=True,
            text=True,
            timeout=60,
            env=_env(self.tmp, self.bin, **{**defaults, **env}),
        )
        assert proc.returncode == 0, proc.stderr

    def ops(self) -> str:
        path = self.calls / "logger"
        lines = path.read_text().splitlines() if path.exists() else []
        return "\n".join(ln for ln in lines if "ghsci-ops" in ln)

    def called(self, name: str) -> str:
        path = self.calls / name
        return path.read_text() if path.exists() else ""


@pytest.fixture
def watchdog(tmp_path: Path, endpoint: Endpoint) -> Watchdog:
    return Watchdog(tmp_path, endpoint)


def _urls(endpoint: Endpoint, *, ops: bool) -> dict[str, str]:
    urls = {"GHSCI_HEARTBEAT_URL": f"{endpoint.base}/live"}
    if ops:
        urls["GHSCI_OPS_HEARTBEAT_URL"] = f"{endpoint.base}/ops"
    return urls


def test_no_url_means_no_ping_at_all(watchdog: Watchdog, endpoint: Endpoint) -> None:
    watchdog.run()
    assert endpoint.requests == []


def test_a_healthy_tick_pings_liveness(watchdog: Watchdog, endpoint: Endpoint) -> None:
    watchdog.run(**_urls(endpoint, ops=False))
    assert [p for p, _ in endpoint.pings("/live")] == ["/live"]
    assert endpoint.pings("/live")[0][1].startswith("ok, ready")


def test_a_wedged_api_is_restarted_and_fails_liveness(
    watchdog: Watchdog, endpoint: Endpoint
) -> None:
    watchdog.run(HEALTH_RC="7", **_urls(endpoint, ops=False))
    assert "restart ghsci-api" in watchdog.called("systemctl")
    path, body = endpoint.pings("/live")[0]
    assert path == "/live/fail" and "ghsci-api restarted" in body


def test_a_page_goes_to_the_ops_check_and_leaves_liveness_alone(
    watchdog: Watchdog, endpoint: Endpoint
) -> None:
    watchdog.run(DF_PCT="91", **_urls(endpoint, ops=True))
    ops = endpoint.pings("/ops")
    assert ops[0][0] == "/ops/fail" and "is 91% full" in ops[0][1]
    assert [p for p, _ in endpoint.pings("/live")] == ["/live"]


def test_without_an_ops_check_a_page_fails_liveness(
    watchdog: Watchdog, endpoint: Endpoint
) -> None:
    watchdog.run(DF_PCT="91", **_urls(endpoint, ops=False))
    path, body = endpoint.pings("/live")[0]
    assert path == "/live/fail" and "PAGE: " in body and "91% full" in body


def test_warnings_ride_on_an_ok_ops_ping(
    watchdog: Watchdog, endpoint: Endpoint
) -> None:
    watchdog.run(DF_PCT="75", **_urls(endpoint, ops=True))
    path, body = endpoint.pings("/ops")[0]
    assert path == "/ops" and "WARN: " in body and "75% full" in body


@pytest.mark.parametrize(
    ("pct", "expected"),
    [("40", None), ("70", "WARN"), ("85", "PAGE"), ("99", "PAGE")],
)
def test_disk_thresholds(watchdog: Watchdog, pct: str, expected: str | None) -> None:
    watchdog.run(DF_PCT=pct)
    if expected is None:
        assert "full" not in watchdog.ops()
    else:
        assert f"{expected}: {watchdog.tmp} is {pct}% full" in watchdog.ops()


def test_memory_in_use_and_memory_pressure(watchdog: Watchdog) -> None:
    watchdog.memory(total_kb=100 * 1048576, available_kb=3 * 1048576)
    watchdog.run()
    assert "PAGE: host memory is 97% in use (3 GiB available" in watchdog.ops()
    watchdog.memory(total_kb=100 * 1048576, available_kb=50 * 1048576)
    watchdog.pressure(full_avg60="15.32")
    watchdog.run()
    assert "PAGE: memory pressure: every task stalled on memory for 15.32%" in (
        watchdog.ops()
    )
    watchdog.pressure(full_avg60="3.10")
    watchdog.run()
    assert "WARN: memory pressure" in watchdog.ops()


def _not_after(days: float) -> str:
    when = datetime.now(UTC) + timedelta(days=days)
    return when.strftime("%b %d %H:%M:%S %Y GMT")


@pytest.mark.parametrize(
    ("days", "expected"), [(60, None), (14.5, "WARN"), (3.5, "PAGE")]
)
def test_certificate_expiry(
    watchdog: Watchdog, days: float, expected: str | None
) -> None:
    watchdog.run(GHSCI_WATCHDOG_TLS_HOST="example.org", NOT_AFTER=_not_after(days))
    if expected is None:
        assert "TLS" not in watchdog.ops()
    else:
        assert f"{expected}: the TLS certificate for example.org expires in" in (
            watchdog.ops()
        )


def test_the_certificate_is_fetched_hourly_not_every_tick(watchdog: Watchdog) -> None:
    for _ in range(3):
        watchdog.run(GHSCI_WATCHDOG_TLS_HOST="example.org", NOT_AFTER=_not_after(60))
    assert watchdog.called("openssl").count("s_client") == 1


def test_a_database_not_ready_for_fifteen_minutes_pages(watchdog: Watchdog) -> None:
    watchdog.run(READY_RC="7")
    assert "/api/v1/ready has failed" not in watchdog.ops(), "not on the first tick"
    since = watchdog.tmp / "watchdog-state" / "ready-failing-since"
    since.write_text(str(int(time.time()) - 16 * 60))
    watchdog.run(READY_RC="7")
    assert "PAGE: /api/v1/ready has failed for 16m" in watchdog.ops()
    watchdog.run()
    assert not since.exists(), "a ready answer resets the clock"


# --- the frontend monitor -----------------------------------------------------------------


def test_a_frontend_failure_reaches_the_frontend_check(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    endpoint.responses["/"] = (500, "text/html", "<h1>Bad Gateway</h1>")
    bindir = tmp_path / "bin"
    _stub(bindir, "logger", "exit 0\n")
    proc = subprocess.run(
        ["bash", str(_MONITOR)],
        capture_output=True,
        text=True,
        timeout=60,
        env=_env(
            tmp_path,
            bindir,
            GHSCI_MONITOR_BASE=endpoint.base,
            GHSCI_APP_DIR=str(tmp_path / "no-app"),
            GHSCI_FRONTEND_HEARTBEAT_URL=f"{endpoint.base}/fe",
        ),
    )
    assert proc.returncode == 1
    path, body = endpoint.pings("/fe")[0]
    assert path == "/fe/fail" and "GET / returned 500" in body


# --- the probe for a second host ------------------------------------------------------------

_SHELL = '<!doctype html><script type="module" src="/_app/immutable/entry/start.js"></script>'


def _serve_ghsci(endpoint: Endpoint, *, health: int = 200, ready: int = 200) -> None:
    endpoint.responses.update(
        {
            "/api/v1/health": (
                health,
                "application/json",
                '{"status":"ok","code_version":"abc1234/2.0.0"}',
            ),
            "/api/v1/ready": (
                ready,
                "application/json",
                '{"status":"ready"}' if ready == 200 else '{"status":"not_ready"}',
            ),
            "/": (200, "text/html; charset=utf-8", _SHELL),
        }
    )


def _probe(
    tmp_path: Path, endpoint: Endpoint, *, url: bool = True
) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "GHSCI_PROBE_BASE": endpoint.base,
        "GHSCI_PROBE_STATE_DIR": str(tmp_path / "probe-state"),
    }
    if url:
        env["GHSCI_PROBE_HEARTBEAT_URL"] = f"{endpoint.base}/probe"
    return subprocess.run(
        ["bash", str(_PROBE)], capture_output=True, text=True, timeout=60, env=env
    )


def test_the_probe_pings_when_everything_a_user_sees_works(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    _serve_ghsci(endpoint)
    proc = _probe(tmp_path, endpoint)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert [p for p, _ in endpoint.pings("/probe")] == ["/probe"]


def test_the_probe_fails_when_the_api_is_down(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    _serve_ghsci(endpoint, health=502)
    proc = _probe(tmp_path, endpoint)
    assert proc.returncode == 1
    path, body = endpoint.pings("/probe")[0]
    assert path == "/probe/fail" and "GET /api/v1/health answered 502" in body


def test_readiness_must_fail_three_runs_in_a_row(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    _serve_ghsci(endpoint, ready=503)
    codes = [_probe(tmp_path, endpoint).returncode for _ in range(3)]
    assert codes == [0, 0, 1]
    assert endpoint.pings("/probe")[-1][0] == "/probe/fail"
    _serve_ghsci(endpoint)
    assert _probe(tmp_path, endpoint).returncode == 0


def test_the_probe_without_a_url_only_reports(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    _serve_ghsci(endpoint)
    proc = _probe(tmp_path, endpoint, url=False)
    assert proc.returncode == 0 and proc.stdout.startswith("ok:")
    assert endpoint.pings("/probe") == []


# --- the keepalive while switch.sh has the watchdog paused -------------------------------------


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_a_deploy_keeps_the_heartbeat_alive_and_stops_it_when_done(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    from tests.unit.test_switch_rolls_back import _STUBS, _release

    app = tmp_path / "app"
    old = _release(app, "old", "server_tokens off; # old\n")
    new = _release(app, "new", "server_tokens off; # new\n")
    (app / "current").symlink_to(old)
    etc = tmp_path / "etc"
    (etc / "systemd").mkdir(parents=True)
    (etc / "nginx").mkdir(parents=True)
    bindir = tmp_path / "bin"
    for name, body in _STUBS.items():
        if name == "curl":
            name = "curl-api"
        (bindir).mkdir(exist_ok=True)
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    _stub(
        bindir,
        "curl",
        'for a in "$@"; do last="$a"; done\n'
        f'case "$last" in {endpoint.base}/*) exec "{_CURL}" "$@" ;; esac\n'
        f'exec "{bindir}/curl-api" "$@"\n',
    )
    marker = f"keepalive-{uuid.uuid4().hex}"
    proc = subprocess.run(
        ["bash", str(_DEPLOY / "switch.sh"), new.name],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "APP": str(app),
            "LOG": str(tmp_path / "host.log"),
            "GHSCI_APP_DIR": str(app),
            "GHSCI_PULL_ROOT": str(tmp_path / "pull"),
            "GHSCI_DEPLOY_LOCK_HELD": "1",
            "GHSCI_SYSTEMD_DIR": str(etc / "systemd"),
            "GHSCI_NGINX_DIR": str(etc / "nginx"),
            "GHSCI_ASSET_STORE": str(tmp_path / "assets"),
            "GHSCI_AUTH_SENTINEL": str(tmp_path / "no-sentinel"),
            "GHSCI_BACKUP_ENV": str(tmp_path / "no-backup.env"),
            "GHSCI_OPS_ENV": str(tmp_path / "no-ops.env"),
            "GHSCI_HEARTBEAT_STATE_DIR": str(tmp_path / "hb"),
            "GHSCI_HEARTBEAT_URL": f"{endpoint.base}/live",
            "KEEPALIVE_TEST_MARKER": marker,
        },
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    pings = endpoint.pings("/live")
    assert pings and pings[0][0] == "/live"
    assert "deploy in progress: switch.sh to new" in pings[0][1]
    deadline = time.monotonic() + 5  # a ping already in flight may finish
    while _processes_with(marker) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert _processes_with(marker) == [], "the keepalive outlived switch.sh"


def _processes_with(marker: str) -> list[int]:
    found = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if marker.encode() in (proc / "environ").read_bytes():
                found.append(int(proc.name))
        except OSError:
            continue
    return found
