"""Tier 2 — the restore drill: its dry run, its safety refusals, its evidence.

``deploy/restore_drill.py`` restores the newest off-host backup on the
production host, so the properties that matter most are the ones that keep it
off production: the restore lands in the scratch tree and nowhere else, the
scratch postmaster can never archive into the production repository or listen
on TCP, and the scratch API gets no production secret. The dry run prints the
exact commands the run executes, so those are asserted on the plan.

The run itself needs pgBackRest, Postgres and a backup, none of which exist
here; it is driven end to end with a runner that answers each step the way the
real tools do, which is what proves the evidence (recovery point, recovery time,
every check) is judged correctly — including every way a drill should fail.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import getpass
import hashlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.unit

_DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
RECIPIENT = "age1qaqp2tgjaqfkwga9pw92kc8apx35qhcs4dya0f55q84kgp4u30jqe50s3z"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, _DEPLOY / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bc = _load("backup_config")
drill = _load("restore_drill")


def _env_file(tmp_path: Path, **overrides: str) -> Path:
    values = {
        "GHSCI_BACKUP_S3_ENDPOINT": "s3.example.org",
        "GHSCI_BACKUP_S3_BUCKET": "ghsci-backups",
        "GHSCI_BACKUP_S3_REGION": "eu-south-1",
        "GHSCI_BACKUP_DATA_DIR": str(tmp_path / "data"),
        "GHSCI_BACKUP_PG_DATA": str(tmp_path / "live-pgdata"),
        "GHSCI_BACKUP_LITESTREAM_AGE_RECIPIENT": RECIPIENT,
        **overrides,
    }
    path = tmp_path / "backup.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items() if v))
    return path


@pytest.fixture(autouse=True)
def _no_host_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """A unit started with LoadCredential= hands its children
    CREDENTIALS_DIRECTORY, which the drill prefers to --credentials-dir: a test
    run under such a unit would read that unit's credentials."""
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)


def _plan(tmp_path: Path, *extra: str, env: Path | None = None) -> tuple[int, Any]:
    args = [
        "plan",
        "--backup-env",
        str(env or _env_file(tmp_path)),
        "--scratch-dir",
        str(tmp_path / "scratch" / "drill"),
        # Nothing of the host's: on the deploy box CI runs on, /etc/credstore,
        # /opt/ghsci/current and the identity archive are real, and root's.
        "--app-env",
        str(tmp_path / "absent.env"),
        "--credentials-dir",
        str(tmp_path / "no-credstore"),
        "--release",
        str(tmp_path / "no-release"),
        "--identity-archive",
        str(tmp_path / "no-archive"),
        "--evidence-dir",
        str(tmp_path / "evidence"),
        *extra,  # later flags win, so a test can move the scratch tree
    ]
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        rc = drill.main(args)
    return rc, json.loads(buffer.getvalue())


# --- the dry run ------------------------------------------------------------------


def test_the_dry_run_is_off_without_a_backup_configuration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = drill.main(["plan", "--backup-env", str(tmp_path / "absent.env")])
    assert rc == 2
    assert "not configured" in capsys.readouterr().err


def test_the_dry_run_prints_every_step_and_touches_nothing(tmp_path: Path) -> None:
    rc, plan = _plan(tmp_path)
    assert rc == 0
    assert plan["mode"] == "dry-run" and plan["safety"] == []
    names = [step["name"] for step in plan["steps"]]
    assert names[:5] == [
        "repository-info",
        "anchor",
        "archive-check",
        "restore",
        "start-postgres",
    ]
    assert names.index("verify-database") < names.index("restore-grid")
    assert "litestream-auth.sqlite" in names and names[-1] == "api"
    assert not (tmp_path / "scratch").exists(), "a dry run creates nothing"


def test_what_this_user_cannot_look_into_is_an_unmet_precondition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dry run is for anyone, and on the box a release's venv and a kept
    scratch tree are root's: Python raises PermissionError on looking inside
    either, which the plan reports as a precondition not met."""
    release = tmp_path / "release"
    scratch = tmp_path / "scratch" / "drill"
    scratch.mkdir(parents=True)
    real_stat = Path.stat

    def denied(self: Path, **kwargs: Any) -> Any:
        if self.parent == scratch or release in self.parents:
            raise PermissionError(13, "Permission denied", str(self))
        return real_stat(self, **kwargs)

    monkeypatch.setattr(Path, "stat", denied)
    rc, plan = _plan(tmp_path, "--release", str(release))
    assert rc == 0, plan["safety"]
    unmet = {p["name"] for p in plan["preconditions"] if not p["ok"]}
    assert {"release", "scratch"} <= unmet


def test_the_restore_lands_in_the_scratch_tree_and_nowhere_else(tmp_path: Path) -> None:
    _, plan = _plan(tmp_path)
    restore = next(s for s in plan["steps"] if s["name"] == "restore")["command"]
    scratch = str(tmp_path / "scratch" / "drill")
    assert f"--pg1-path={scratch}/pgdata" in restore
    # Tablespaces restore to their ORIGINAL paths unless remapped: every one is.
    assert f"--tablespace-map-all={scratch}/tablespaces" in restore
    assert "--archive-mode=off" in restore
    assert "--db-include=ghsci" in restore
    assert not any(str(tmp_path / "live-pgdata") in arg for arg in restore)


def test_the_scratch_postmaster_cannot_archive_or_listen(tmp_path: Path) -> None:
    """On the command line, because postgresql.auto.conf comes back from
    production and the command line is the one thing it cannot override."""
    _, plan = _plan(tmp_path)
    start = next(s for s in plan["steps"] if s["name"] == "start-postgres")["command"]
    options = start[start.index("-o") + 1]
    for setting in (
        "-c archive_mode=off",
        "-c listen_addresses=",
        "-p 5533",
        "-c hot_standby=off",
    ):
        assert setting in options, setting
    assert f"unix_socket_directories={tmp_path}/scratch/drill/run" in options
    assert "archive_mode = off" in plan["postgresql_conf"]


def test_the_scratch_api_gets_no_production_secret(tmp_path: Path) -> None:
    app_env = tmp_path / "app.env"
    app_env.write_text(
        "GHSCI_STORAGE__DSN=postgresql://ghsci:hunter2@localhost:5433/ghsci\n"
        "GHSCI_AUTH__SECRET_KEY=s3cret\nGHSCI_STORAGE__SCHEMA_NAME=ghsci\n"
    )
    cfg = drill.config_from_args(
        _args(tmp_path, app_env=str(app_env), release=str(tmp_path / "release"))
    )
    env = drill.api_env(cfg, role="ghsci", port=1234)
    assert env["GHSCI_AUTH__MODE"] == "disabled"
    assert env["GHSCI_AUTH__SENTINEL_PATH"].startswith(str(cfg.scratch))
    assert env["GHSCI_STORAGE__DSN"] == (
        f"postgresql://ghsci@/ghsci?host={cfg.run_dir}&port={cfg.scratch_port}"
    )
    assert "hunter2" not in json.dumps(env) and "s3cret" not in json.dumps(env)
    assert not any(k.startswith(("PGBACKREST", "LITESTREAM")) for k in env)


@pytest.mark.parametrize(
    ("extra", "problem"),
    [
        (["--scratch-dir", "/var/lib/postgresql/17/main/drill"], "live data directory"),
        (["--scratch-dir", "/opt/ghsci/drill"], "/opt/ghsci"),
        (["--scratch-dir", "/drill"], "two levels deep"),
        (["--scratch-port", "5433"], "production port"),
    ],
)
def test_dangerous_drills_are_refused(
    tmp_path: Path, extra: list[str], problem: str
) -> None:
    env = _env_file(tmp_path, GHSCI_BACKUP_PG_DATA="/var/lib/postgresql/17/main")
    rc, plan = _plan(tmp_path, *extra, env=env)
    assert rc == 1
    assert any(problem in p for p in plan["safety"]), plan["safety"]


def test_a_scratch_tree_overlapping_ghscis_data_is_refused(tmp_path: Path) -> None:
    env = _env_file(tmp_path, GHSCI_BACKUP_DATA_DIR=str(tmp_path / "scratch"))
    rc, plan = _plan(tmp_path, env=env)
    assert rc == 1
    assert any("GHSCI's data" in p for p in plan["safety"])


# --- the run, driven by a runner that answers like the real tools ------------------

NOW = 1_800_000_000.0
PROJECT = "7f0c1f1e-0000-4000-8000-000000000001"
KEPT, GONE = "a" * 64, "b" * 64
INFO = [
    {
        "name": "ghsci",
        "backup": [
            {
                "label": "20270115-014700F",
                "type": "full",
                "timestamp": {"start": NOW - 90_000, "stop": NOW - 86_400},
                "info": {"size": 10_000, "repository": {"size": 4_000}},
            },
            {
                "label": "20270115-014700F_20270116-014700D",
                "type": "diff",
                "timestamp": {"start": NOW - 4_000, "stop": NOW - 3_600},
                "info": {"size": 12_000, "repository": {"size": 900}},
            },
        ],
    }
]


class FakeProcess:
    returncode = None

    def poll(self) -> None:
        return None

    def terminate(self) -> None:
        self.returncode = -15

    def wait(self, timeout: float | None = None) -> int:
        return -15

    def kill(self) -> None:
        pass


class FakeRunner(drill.Runner):
    def __init__(self, **overrides: Any) -> None:
        super().__init__()
        self.clock = NOW
        self.calls: list[dict[str, Any]] = []
        self.outputs: dict[str, tuple[int, str]] = {
            "repository-info": (0, json.dumps(INFO)),
            "anchor": (0, "1A/2B3C4D5E|1800000000|300|42|f"),
            "promoted": (0, "f"),
            "inventory": (0, json.dumps({"created": NOW, "files": {}})),
            "grid-digests": (0, f"{PROJECT}|{KEPT}\n{PROJECT}|{GONE}\n"),
            "verify-database": (0, "1A/2B3C4F00|1799999990|t|2|ghsci"),
        }
        self.http: dict[str, tuple[int, str]] = {
            "/api/v1/health": (200, '{"status": "ok"}'),
            "/api/v1/ready": (200, '{"status": "ready", "checks": {"db": "ok"}}'),
            "/api/v1/projects": (200, json.dumps([{"id": "a"}, {"id": "b"}])),
        }
        for key, value in overrides.items():
            target = self.http if key.startswith("/") else self.outputs
            target[key.replace("_", "-") if not key.startswith("/") else key] = value
        self.grid_files = [KEPT, GONE]
        self.contents: dict[str, bytes] = {}
        self.postgresql_conf = ""
        self.api_env: dict[str, str] = {}

    def run(self, name, argv, *, user, env=None, timeout=None):  # type: ignore[override]
        self.calls.append({"name": name, "argv": argv, "user": user, "env": env or {}})
        self.clock += 120
        if name == "start-postgres":
            pgdata = Path(argv[argv.index("-D") + 1])
            self.postgresql_conf = (pgdata / "postgresql.conf").read_text()
        if name.startswith("litestream-") and self.outputs.get(name, (0, ""))[0] == 0:
            _identity_db(Path(argv[argv.index("-o") + 1]), users=3)
        if name == "restore-grid":
            [wanted] = [a for a in argv if a.startswith("--files-from=")]
            for line in Path(wanted.partition("=")[2]).read_text().splitlines():
                file = Path(argv[-1]) / line
                if file.stem in self.grid_files:
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_bytes(self.contents.get(file.name, b""))
        rc, stdout = self.outputs.get(name, (0, ""))
        return drill.Result(rc, stdout, "" if rc == 0 else f"{name} broke", 1.0)

    def spawn(self, name, argv, *, user, env, log):  # type: ignore[override]
        self.api_env = env
        return FakeProcess()

    def http_get(self, url: str, timeout: float = 10.0) -> tuple[int, str]:
        self.clock += 1
        path = "/" + url.split("/", 3)[3]
        return self.http.get(path, (404, ""))

    def sleep(self, seconds: float) -> None:
        self.clock += seconds

    def now(self) -> float:
        return self.clock


def _identity_db(path: Path, *, users: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("CREATE TABLE auth_user (id INTEGER PRIMARY KEY)")
    con.executemany("INSERT INTO auth_user VALUES (?)", [(i,) for i in range(users)])
    # The control plane's projects, which the API lists (two, as the fake does):
    # "c" is being deleted, so the API hides it, and so must the count;
    # "b"'s deletion failed, so it shows again.
    con.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, rerun_of_project_id TEXT)")
    con.executemany("INSERT INTO projects (id) VALUES (?)", [("a",), ("b",), ("c",)])
    con.execute("CREATE TABLE project_deletion_operation (project_id TEXT, stage TEXT)")
    con.executemany(
        "INSERT INTO project_deletion_operation VALUES (?, ?)",
        [("b", "failed"), ("c", "pending")],
    )
    con.commit()
    con.close()


def _args(tmp_path: Path, **overrides: Any) -> argparse.Namespace:
    if "backup_env" not in overrides:  # one file per tmp_path: never overwrite one
        overrides["backup_env"] = _env_file(tmp_path)
    values = {
        "scratch_dir": str(tmp_path / "scratch" / "drill"),
        "scratch_port": 0,
        "evidence_dir": str(tmp_path / "evidence"),
        "release": str(tmp_path / "release"),
        "app_env": str(tmp_path / "absent.env"),
        "credentials_dir": str(tmp_path / "credstore"),
        "identity_archive": str(tmp_path / "archive"),
        "rpo_seconds": 3600,
        "rto_seconds": 4 * 3600,
        "keep_scratch": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


@pytest.fixture
def host(tmp_path: Path) -> Path:
    """The production side of the drill: live identity DBs, a release, secrets."""
    _identity_db(tmp_path / "data" / "auth.sqlite", users=3)
    _identity_db(tmp_path / "data" / "global.sqlite", users=0)
    release = tmp_path / "release"
    release.mkdir()
    (release / "release.env").write_text("GHSCI_CODE_VERSION=abc1234/2.0.0\n")
    credstore = tmp_path / "credstore"
    credstore.mkdir()
    for name in bc.CREDENTIALS:
        (credstore / name).write_text(f"secret-{name}\n")
    return tmp_path


def _drill(tmp_path: Path, runner: FakeRunner, **overrides: Any) -> dict[str, Any]:
    cfg = drill.config_from_args(_args(tmp_path, **overrides))
    # Both roles played by whoever runs the tests: the run chowns to them.
    me = getpass.getuser()
    cfg = dataclasses.replace(cfg, pg_user=me, service_user=me)
    return drill.Drill(cfg, runner).run()


def test_a_good_backup_passes_every_check(host: Path) -> None:
    runner = FakeRunner()
    evidence = _drill(host, runner)

    assert evidence["error"] is None
    assert {k: v["ok"] for k, v in evidence["checks"].items()} == dict.fromkeys(
        evidence["checks"], True
    )
    assert evidence["status"] == "pass"
    assert evidence["backup"]["label"].endswith("D"), "the newest backup, not the full"
    assert evidence["rpo"]["anchor_lsn"] == "1A/2B3C4D5E"
    assert evidence["rpo"]["reached_anchor"] is True
    assert evidence["rpo"]["exposure_bound_s"] == 300
    assert 0 < evidence["rto"]["seconds"] <= 4 * 3600
    assert evidence["identity"]["source"] == "litestream"
    assert evidence["identity"]["databases"]["auth.sqlite"]["users"] == 3
    assert evidence["release"] == "abc1234/2.0.0"


def test_the_run_restores_into_scratch_with_secrets_only_in_the_environment(
    host: Path,
) -> None:
    runner = FakeRunner()
    _drill(host, runner)

    restore = next(c for c in runner.calls if c["name"] == "restore")
    assert restore["env"]["PGBACKREST_REPO1_CIPHER_PASS"] == (
        "secret-ghsci-backup-cipher-pass"
    )
    for call in runner.calls:
        assert not any("secret-" in arg for arg in call["argv"]), call["name"]
    assert "archive_mode = off" in runner.postgresql_conf
    assert runner.api_env["GHSCI_AUTH__MODE"] == "disabled"
    assert not any(k.startswith("PGBACKREST") for k in runner.api_env)
    # The anchor is read before the check that ships its segment off the box.
    order = [c["name"] for c in runner.calls]
    assert order.index("anchor") < order.index("archive-check") < order.index("restore")


def test_everything_scratch_is_stopped_and_removed(host: Path) -> None:
    runner = FakeRunner()
    _drill(host, runner)
    assert "stop-postgres" in [c["name"] for c in runner.calls]
    assert not (host / "scratch" / "drill").exists()
    assert (host / "evidence" / "last-logs").is_dir(), "logs outlive the scratch tree"


@pytest.mark.parametrize(
    ("overrides", "failed"),
    [
        (
            {"verify_database": (0, "1A/2B3C0000|1799999990|f|2|ghsci")},
            "reached_anchor",
        ),
        ({"anchor": (0, "1A/2B3C4D5E|1800000000|300|9000|t")}, "archiver_healthy"),
        ({"anchor": (0, "1A/2B3C4D5E|1800000000|7200|42|f")}, "rpo_within_objective"),
        ({"/api/v1/ready": (503, '{"status": "not_ready"}')}, "api_ready"),
        ({"/api/v1/projects": (200, "[]")}, "sample_query"),
    ],
)
def test_each_shortfall_fails_the_drill(
    host: Path, overrides: dict[str, Any], failed: str
) -> None:
    evidence = _drill(host, FakeRunner(**overrides))
    assert evidence["status"] == "fail"
    assert evidence["checks"][failed]["ok"] is False, evidence["checks"][failed]


def test_a_grid_file_the_store_lost_fails_the_drill_by_name(host: Path) -> None:
    runner = FakeRunner()
    runner.grid_files = [KEPT]
    evidence = _drill(host, runner)
    assert evidence["status"] == "fail" and evidence["error"] is None
    check = evidence["checks"]["grid_files_restored"]
    assert check["ok"] is False
    assert f"{PROJECT}/{GONE}" in check["detail"] and KEPT not in check["detail"]


@pytest.mark.parametrize("damage", ["none", "manifest", "content", "missing"])
def test_saved_snapshot_integrity(host: Path, damage: str) -> None:
    """Only the off-host inventory survives loss of the source disk."""
    folder = Path("city_snapshots", PROJECT)
    live = host / "data" / "artifacts" / folder
    live.mkdir(parents=True)
    old = live / "aa11.json"
    first, second = (hashlib.sha256(data).hexdigest() for data in (b"one", b"two"))
    old.write_text(json.dumps({"files": [{"sha256": first}, {"sha256": second}]}))
    blobs = live / "sha256"
    blobs.mkdir()
    (blobs / first).write_bytes(b"one")
    (blobs / second).write_bytes(b"two")
    runner = FakeRunner()
    runner.grid_files = [KEPT, GONE, "aa11", first, second]
    runner.contents = {old.name: old.read_bytes(), first: b"one", second: b"two"}
    files = drill.inventory.inventory((host / "data/artifacts").resolve())
    runner.outputs["inventory"] = (0, json.dumps({"created": NOW, "files": files}))
    live.rename(live.with_name("gone"))
    if damage == "missing":
        runner.grid_files.remove(second)
    elif damage == "manifest":
        runner.contents[old.name] = b"{}"
    elif damage == "content":
        runner.contents[first] = b"bad"

    evidence = _drill(host, runner)
    check = evidence["checks"]["grid_files_restored"]
    if damage == "none":
        assert check["ok"] is True, check
        return
    assert evidence["status"] == "fail" and not check["ok"]
    if damage == "missing":
        assert str(folder / "sha256" / second) in check["detail"]
    else:
        name = old.name if damage == "manifest" else first
        assert f"corrupt: {folder}" in check["detail"] and name in check["detail"]


def test_invalid_snapshot_digest_stops_before_copy(host: Path) -> None:
    folder = host / "data" / "artifacts" / "city_snapshots" / PROJECT
    folder.mkdir(parents=True)
    manifest = folder / "aa11.json"
    manifest.write_text(json.dumps({"files": [{"sha256": "../other"}]}))
    with pytest.raises(ValueError, match="invalid snapshot digest"):
        drill.inventory.inventory((host / "data/artifacts").resolve())


@pytest.mark.parametrize(
    "record",
    [
        {"created": NOW - 3601, "files": {}},
        {"created": NOW, "files": {"../unsafe": KEPT}},
        {"created": NOW, "files": {"city_snapshots/a/aa.json": "bad"}},
    ],
)
def test_unusable_inventory_stops_restore(host: Path, record: dict[str, Any]) -> None:
    runner = FakeRunner()
    runner.outputs["inventory"] = (0, json.dumps(record))
    evidence = _drill(host, runner)
    assert evidence["status"] == "fail"
    assert all(call["name"] != "restore-grid" for call in runner.calls)


def test_a_grid_file_newer_than_the_objective_may_not_be_copied_yet(
    host: Path,
) -> None:
    live = host / "data" / "artifacts" / PROJECT / "grid" / f"{GONE}.tif"
    live.parent.mkdir(parents=True)
    live.touch()
    runner = FakeRunner()
    runner.grid_files = [KEPT]
    for age, ok in ((600, True), (2 * 3600, False)):
        os.utime(live, (NOW - age, NOW - age))
        evidence = _drill(host, runner)
        assert evidence["checks"]["grid_files_restored"]["ok"] is ok


def test_a_drill_slower_than_the_rto_fails(host: Path) -> None:
    evidence = _drill(host, FakeRunner(), rto_seconds=60)
    assert evidence["checks"]["rto_within_objective"]["ok"] is False
    assert evidence["status"] == "fail"


def test_a_failed_restore_is_recorded_and_nothing_is_left_running(host: Path) -> None:
    runner = FakeRunner(restore=(1, ""))
    evidence = _drill(host, runner)
    assert evidence["status"] == "fail"
    assert "restore failed" in evidence["error"]
    names = [c["name"] for c in runner.calls]
    assert "start-postgres" not in names and "stop-postgres" not in names
    assert not (host / "scratch" / "drill").exists()


def test_identity_from_the_local_archive_is_not_off_host(host: Path) -> None:
    archive = host / "archive"
    archive.mkdir()
    for name in bc.IDENTITY_DATABASES:
        _identity_db(archive / f"{name}.20270116T010000Z", users=2)
    env = _env_file(
        host,
        GHSCI_BACKUP_IDENTITY_STREAM="off",
        GHSCI_BACKUP_LITESTREAM_AGE_RECIPIENT="",
    )
    evidence = _drill(host, FakeRunner(), backup_env=env)
    assert evidence["identity"]["source"] == "local_archive"
    assert evidence["checks"]["identity_restored"]["ok"] is True
    assert evidence["checks"]["identity_off_host"]["ok"] is False
    assert evidence["status"] == "fail"


def test_a_scratch_tree_that_is_not_a_drills_is_never_deleted(host: Path) -> None:
    scratch = host / "scratch" / "drill"
    scratch.mkdir(parents=True)
    (scratch / "somebody-elses.txt").write_text("keep me")
    evidence = _drill(host, FakeRunner())
    assert evidence["status"] == "fail"
    assert "not a drill's" in evidence["error"]
    assert (scratch / "somebody-elses.txt").read_text() == "keep me"


def test_evidence_is_written_where_the_watchdog_reads_it(host: Path) -> None:
    evidence = _drill(host, FakeRunner(**{"/api/v1/ready": (503, "{}")}))
    path = drill.write_evidence(host / "evidence", evidence)
    latest = (host / "evidence" / "latest.json").read_text()
    assert path.read_text() == latest
    # The watchdog pages on exactly this line (ghsci-watchdog.sh).
    assert '"status": "fail"' in latest


def test_identity_databases_are_read_without_creating_sidecars(host: Path) -> None:
    """Root opening a WAL database may create root-owned -shm/-wal beside it,
    which would lock the API out of the live identity store."""
    live = host / "data" / "auth.sqlite"
    for suffix in ("-wal", "-shm"):
        Path(f"{live}{suffix}").unlink(missing_ok=True)
    summary = drill.sqlite_summary(live)
    assert summary == {"integrity": "ok", "tables": 3, "users": 3}
    assert not Path(f"{live}-shm").exists() and not Path(f"{live}-wal").exists()


def _plane(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, rerun_of_project_id TEXT)")
    con.execute("CREATE TABLE project_deletion_operation (project_id TEXT, stage TEXT)")
    return con


def test_a_restored_plane_counts_rows_still_in_its_wal(tmp_path: Path) -> None:
    """A backup copies the db and its -wal while a writer holds uncheckpointed
    rows; the count must read them, as the restored API does."""
    live = tmp_path / "live"
    live.mkdir()
    writer = _plane(live / "global.sqlite")
    writer.execute("INSERT INTO projects (id) VALUES ('p1')")
    restored = tmp_path / "restored"
    restored.mkdir()
    for suffix in ("", "-wal"):
        (restored / f"global.sqlite{suffix}").write_bytes(
            (live / f"global.sqlite{suffix}").read_bytes()
        )
    writer.close()
    assert drill.plane_project_count(restored / "global.sqlite") == 1


def test_the_plane_is_not_counted_once_the_scratch_api_has_exited(host: Path) -> None:
    """Root's read-only open could recreate the WAL sidecars, root-owned, once
    the API no longer holds the file: no API, no count."""

    class Exited(FakeProcess):
        returncode = 1

        def poll(self) -> int:  # type: ignore[override]
            return 1

    class ExitingRunner(FakeRunner):
        def spawn(self, name, argv, *, user, env, log):  # type: ignore[override]
            super().spawn(name, argv, user=user, env=env, log=log)
            return Exited()

    evidence = _drill(host, ExitingRunner())

    assert evidence["api"]["projects_counted"] is None
    assert evidence["checks"]["sample_query"]["ok"] is False


def test_the_drill_hides_the_deletions_the_app_hides(tmp_path: Path) -> None:
    from ghsci.storage.interfaces.deletion import (
        ACTIVE_DELETION_STAGES,
        DELETION_STAGES,
    )

    ended = (DELETION_STAGES[-1], "failed")
    con = _plane(tmp_path / "global.sqlite")
    for stage in (*ACTIVE_DELETION_STAGES, *ended):
        con.execute("INSERT INTO projects (id) VALUES (?)", (stage,))
        con.execute(
            "INSERT INTO project_deletion_operation VALUES (?, ?)", (stage, stage)
        )
    # a snapshot being run again
    con.execute("INSERT INTO projects VALUES ('hidden', 'its-source')")
    counted = drill.plane_project_count(tmp_path / "global.sqlite")
    con.close()
    assert counted == len(ended)


# --- parsing --------------------------------------------------------------------------


def test_the_newest_backup_is_chosen_by_stop_time() -> None:
    newest = drill.newest_backup(INFO)
    assert newest["type"] == "diff" and newest["size_bytes"] == 12_000
    with pytest.raises(drill.DrillError, match="no backup yet"):
        drill.newest_backup([{"name": "ghsci", "backup": []}])
    with pytest.raises(drill.DrillError, match="no stanza"):
        drill.newest_backup([])


def test_sql_is_never_built_from_unvalidated_input() -> None:
    with pytest.raises(drill.DrillError):
        drill.verify_sql("ghsci; DROP TABLE x", "0/0")
    with pytest.raises(drill.DrillError):
        drill.verify_sql("ghsci", "0/0'); DROP TABLE x; --")
    with pytest.raises(drill.DrillError):
        drill.grid_digests_sql("ghsci; DROP TABLE x")
