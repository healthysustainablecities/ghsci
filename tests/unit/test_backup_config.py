"""Tier 2 — off-host backup configuration: rendered from one file, never weakened.

``deploy/backup_config.py`` renders pgBackRest, Litestream, Postgres and systemd
configuration from ``/etc/ghsci-backup/backup.env``. What matters is what must
never be true of the result — a secret in a config file, encryption off, an
identity stream with no recipient, an archive interval longer than the recovery
point objective — and that the units, the wrapper and the renderer agree on
every name and path, because each is installed separately and a mismatch only
shows on the night the backup does not run.
"""

from __future__ import annotations

import configparser
import importlib.util
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_DEPLOY = _ROOT / "deploy"
_UNITS = _DEPLOY / "systemd"
# A syntactically valid age X25519 recipient (bech32 "age" + 32 bytes).
RECIPIENT = "age1qaqp2tgjaqfkwga9pw92kc8apx35qhcs4dya0f55q84kgp4u30jqe50s3z"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "backup_config", _DEPLOY / "backup_config.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["backup_config"] = module
    spec.loader.exec_module(module)
    return module


bc = _module()

_MINIMAL = {
    "GHSCI_BACKUP_S3_ENDPOINT": "s3.example.org",
    "GHSCI_BACKUP_S3_BUCKET": "ghsci-backups",
    "GHSCI_BACKUP_S3_REGION": "eu-south-1",
    "GHSCI_BACKUP_LITESTREAM_AGE_RECIPIENT": RECIPIENT,
}


def _settings(**overrides: str):
    return bc.settings_from_mapping({**_MINIMAL, **overrides})


# --- parsing and validation ------------------------------------------------------


def test_the_env_file_is_parsed_not_sourced() -> None:
    parsed = bc.parse_env(
        "# comment\n\nexport GHSCI_BACKUP_S3_BUCKET='b-1'\n"
        'GHSCI_BACKUP_S3_REGION="r"\nGHSCI_BACKUP_S3_PREFIX=p/q # trailing note\n'
    )
    assert parsed == {
        "GHSCI_BACKUP_S3_BUCKET": "b-1",
        "GHSCI_BACKUP_S3_REGION": "r",
        "GHSCI_BACKUP_S3_PREFIX": "p/q",
    }
    with pytest.raises(bc.ConfigError, match="line 1"):
        bc.parse_env("rm -rf /\n")


def test_defaults_describe_the_production_cluster() -> None:
    s = _settings()
    assert (s.pg_version, s.pg_cluster, s.pg_port) == ("17", "main", 5433)
    assert s.pg_data == "/var/lib/postgresql/17/main"
    assert s.pg_unit == "postgresql@17-main.service"
    assert s.data_dir == "/mnt/work/ghsci/data"
    assert s.litestream


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"GHSCI_BACKUP_S3_BUCKET": ""}, "required"),
        ({"GHSCI_BACKUP_S3_ENDPOINT": "https://s3.example.org"}, "without https"),
        ({"GHSCI_BACKUP_S3_BUCKET": "Bad_Bucket"}, "bucket"),
        ({"GHSCI_BACKUP_S3_PREFIX": "/abs"}, "prefix"),
        ({"GHSCI_BACKUP_S3_PREFIX": "a/../b"}, r"\.\."),
        ({"GHSCI_BACKUP_S3_URI_STYLE": "virtual"}, "host or path"),
        ({"GHSCI_BACKUP_S3_REGION": "$HOME"}, r"\$"),
        ({"GHSCI_BACKUP_PG_VERSION": "14"}, "15"),
        ({"GHSCI_BACKUP_PG_ARCHIVE_TIMEOUT_S": "7200"}, "objective is one hour"),
        ({"GHSCI_BACKUP_LITESTREAM_AGE_RECIPIENT": ""}, "age public key"),
        ({"GHSCI_BACKUP_LITESTREAM_AGE_RECIPIENT": "age1bad"}, "age public key"),
        ({"GHSCI_BACKUP_RETENTION_DAYS": "3"}, "unknown setting"),
    ],
)
def test_settings_that_would_weaken_a_backup_are_refused(
    overrides: dict[str, str], message: str
) -> None:
    with pytest.raises(bc.ConfigError, match=message):
        _settings(**overrides)


def test_the_shipped_example_is_complete_but_refuses_its_placeholder_key() -> None:
    """Every setting the example names is a real one, and the one value nobody
    can guess — the age recipient — must be replaced before anything renders."""
    example = bc.parse_env((_DEPLOY / "backup" / "backup.env.example").read_text())
    with pytest.raises(bc.ConfigError, match="age public key"):
        bc.settings_from_mapping(example)
    example["GHSCI_BACKUP_LITESTREAM_AGE_RECIPIENT"] = RECIPIENT
    s = bc.settings_from_mapping(example)
    assert s.pg_archive_timeout_s == 300 and s.s3_prefix == "ghsci/hpc4ai"


def test_identity_streaming_off_needs_no_recipient_and_renders_no_litestream() -> None:
    s = _settings(
        GHSCI_BACKUP_IDENTITY_STREAM="off", GHSCI_BACKUP_LITESTREAM_AGE_RECIPIENT=""
    )
    assert bc.LITESTREAM_CONF not in bc.rendered_files(s)
    with pytest.raises(bc.ConfigError):
        bc.render_litestream(s)


def test_the_grid_files_are_copied_encrypted_from_the_data_folder() -> None:
    conf = configparser.ConfigParser()
    conf.read_string(
        bc.render_rclone(
            _settings(
                GHSCI_BACKUP_DATA_DIR="/srv/data", GHSCI_BACKUP_S3_URI_STYLE="path"
            )
        )
    )
    assert conf["data"]["remote"] == "/srv/data/artifacts"
    assert conf["store"]["endpoint"] == "https://s3.example.org"
    assert conf["store"]["force_path_style"] == "true"
    assert conf["grid"]["type"] == "crypt"
    assert conf["grid"]["remote"] == "store:ghsci-backups/ghsci/grid"


def test_artifact_copy_publishes_inventory_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deploy import artifact_inventory as inventory

    assert "/opt/ghsci/deploy/artifact_inventory.py" in _unit(
        "ghsci-grid-backup.service"
    )
    assert "OnCalendar=" in _unit("ghsci-grid-backup.timer")
    digest = "a" * 64
    paths = [
        f"abc/grid/{digest}.tif",
        f"abc/rasters/{digest}.json",
        f"abc/rasters/{digest}.scope.tif",
        "abc/reports/aaa/spatial.en.abc.pdf",
    ]
    for name in [*paths, "abc/grid/.tmp.tif", "city_snapshots/abc/sha256/" + digest]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"data")
    calls: list[list[str]] = []

    def run(argv: list[str], *, check: bool) -> None:
        assert check
        calls.append(argv)
        if argv[1] == "copy":
            assert "--ignore-existing" in argv and argv[-2:] == ["data:", "grid:"]
            assert sorted(
                Path(argv[3].split("=")[1]).read_text().splitlines()
            ) == sorted(paths)
        else:
            assert argv[1] == "copyto"
            assert sorted(inventory.read(Path(argv[-2]).read_text())) == sorted(paths)

    monkeypatch.setattr(subprocess, "run", run)
    inventory.publish(tmp_path, ["rclone"])
    assert len(calls) == 3 and calls[-1][-1] == "grid:inventory/latest.json"

    def prune_during_copy(argv: list[str], *, check: bool) -> None:
        assert argv[1] == "copy" and check
        (tmp_path / paths[-1]).unlink()

    monkeypatch.setattr(subprocess, "run", prune_during_copy)
    with pytest.raises(FileNotFoundError, match="spatial.en.abc.pdf"):
        inventory.publish(tmp_path, ["rclone"])


# --- what is rendered ---------------------------------------------------------------


def test_pgbackrest_encrypts_and_retains_14_daily_and_8_weekly() -> None:
    conf = bc.render_pgbackrest(_settings())
    assert "repo1-cipher-type=aes-256-cbc" in conf
    for line in (
        "repo1-retention-full=8",
        "repo1-retention-full-type=count",
        "repo1-retention-diff=14",
        "repo1-retention-archive-type=diff",
        "repo1-retention-archive=14",
        "repo1-type=s3",
        "repo1-s3-endpoint=s3.example.org",
        "repo1-s3-bucket=ghsci-backups",
        "repo1-path=/ghsci/pgbackrest",
        "archive-async=y",
        "archive-push-queue-max=4GiB",
        "pg1-path=/var/lib/postgresql/17/main",
        "pg1-port=5433",
        "[ghsci]",
    ):
        assert line in conf.splitlines(), line


def test_no_secret_is_ever_rendered_into_a_file() -> None:
    files = bc.rendered_files(_settings())
    for path, content in files.items():
        settings = [
            ln for ln in content.splitlines() if not ln.lstrip().startswith("#")
        ]
        body = "\n".join(settings)
        assert not re.search(
            r"repo1-s3-key\s*=|repo1-s3-key-secret|cipher-pass\s*=", body
        ), path
        assert "access-key-id" not in body and "secret-access-key" not in body, path
        assert not re.search(r"(access_key|password)", body), path
        assert "identities" not in body, path


def test_litestream_streams_both_identity_databases_encrypted() -> None:
    conf = bc.render_litestream(_settings(GHSCI_BACKUP_S3_URI_STYLE="path"))
    for name in ("auth.sqlite", "global.sqlite"):
        assert f"- path: /mnt/work/ghsci/data/{name}" in conf
        assert f"path: ghsci/litestream/{name}" in conf
    assert conf.count(RECIPIENT) == 2
    assert "endpoint: https://s3.example.org" in conf
    assert "force-path-style: true" in conf
    assert "retention: 336h" in conf  # 14 days, like the Postgres PITR window
    # Litestream expands $VARS anywhere in the file: nothing else may carry one.
    assert "$" not in conf


def test_a_restore_config_takes_the_identity_from_the_environment_only() -> None:
    conf = bc.render_litestream(_settings(), restore=True)
    assert conf.count("${LITESTREAM_AGE_IDENTITY}") == 2
    assert "AGE-SECRET-KEY" not in conf


def test_archiving_runs_through_the_wrapper_with_the_clusters_credentials() -> None:
    conf = bc.render_archive_conf(_settings(GHSCI_BACKUP_PG_ARCHIVE_TIMEOUT_S="120"))
    assert "archive_mode = on" in conf
    assert "wal_level = replica" in conf
    assert "archive_timeout = 120" in conf
    command = re.search(r"^archive_command = '(.*)'$", conf, re.M)
    assert command is not None
    assert command.group(1).startswith(
        f"{bc.WRAPPER} --credentials-dir /run/credentials/postgresql@17-main.service -- "
    )
    assert (
        "--config=/etc/ghsci-backup/pgbackrest.conf --stanza=ghsci archive-push %p"
        in (command.group(1))
    )


def test_every_file_lands_where_its_reader_looks(tmp_path: Path) -> None:
    files = bc.rendered_files(_settings(GHSCI_BACKUP_PG_VERSION="18"))
    assert set(files) == {
        Path("/etc/ghsci-backup/pgbackrest.conf"),
        Path("/etc/ghsci-backup/litestream.yml"),
        Path("/etc/ghsci-backup/rclone.conf"),
        Path("/etc/postgresql/18/main/conf.d/ghsci-archive.conf"),
        Path(
            "/etc/systemd/system/postgresql@18-main.service.d/ghsci-backup-credentials.conf"
        ),
    }
    written = bc.write_files(files, tmp_path)
    assert len(written) == 5
    target = tmp_path / "etc/ghsci-backup/pgbackrest.conf"
    assert target.read_text() == files[Path("/etc/ghsci-backup/pgbackrest.conf")]
    assert oct(target.stat().st_mode & 0o777) == "0o644"
    assert bc.write_files(files, tmp_path) == [], "an unchanged render rewrites nothing"


def test_the_render_cli_writes_and_the_check_cli_refuses(tmp_path: Path) -> None:
    env = tmp_path / "backup.env"
    env.write_text("".join(f"{k}={v}\n" for k, v in _MINIMAL.items()))
    assert bc.main(["render", "--env", str(env), "--root", str(tmp_path / "r")]) == 0
    assert (tmp_path / "r/etc/ghsci-backup/litestream.yml").is_file()
    env.write_text("GHSCI_BACKUP_S3_BUCKET=x\n")
    assert bc.main(["check", "--env", str(env)]) == 1
    assert bc.main(["check", "--env", str(tmp_path / "absent.env")]) == 1


# --- the pieces agree ----------------------------------------------------------------


def _unit(name: str) -> str:
    return (_UNITS / name).read_text()


_BACKUP_UNITS = [
    "ghsci-pg-backup-full.service",
    "ghsci-pg-backup-diff.service",
    "ghsci-pg-backup-incr.service",
    "ghsci-pg-archive-check.service",
    "ghsci-litestream.service",
    "ghsci-grid-backup.service",
    "ghsci-restore-drill.service",
]


@pytest.mark.parametrize("unit", _BACKUP_UNITS)
def test_every_backup_unit_is_skipped_until_provisioned(unit: str) -> None:
    """Off by default: install-backups.sh creates what these conditions name,
    so a box without credentials skips the unit instead of failing it."""
    conditions = re.findall(r"^ConditionPathExists=(\S+)$", _unit(unit), re.M)
    assert conditions, unit
    rendered = {str(p) for p in bc.rendered_files(_settings())} | {
        str(bc.DEFAULT_ENV),
        str(bc.WRAPPER),
    }
    assert set(conditions) <= rendered, conditions


@pytest.mark.parametrize("unit", _BACKUP_UNITS)
def test_secrets_reach_units_only_as_systemd_credentials(unit: str) -> None:
    text = _unit(unit)
    assert not re.search(r"^(EnvironmentFile|Environment)=", text, re.M)
    for name, path in re.findall(r"^LoadCredential=([^:]+):(\S+)$", text, re.M):
        assert name in bc.CREDENTIALS, name
        assert path == f"/etc/credstore/{name}"


def test_the_wrapper_and_the_drop_in_name_the_same_credentials() -> None:
    wrapper = (_UNITS / "ghsci-with-backup-credentials.sh").read_text()
    for name in bc.CREDENTIALS:
        assert name in wrapper, name
    dropin = bc.render_credentials_dropin(_settings())
    named = re.findall(r"^LoadCredential=([^:]+):", dropin, re.M)
    grid = re.findall(
        r"^LoadCredential=([^:]+):", _unit("ghsci-grid-backup.service"), re.M
    )
    # The grid copy runs as the app's user: it never gets the database's passphrase.
    store = {"ghsci-backup-s3-key", "ghsci-backup-s3-secret"}
    assert set(named) == store | {"ghsci-backup-cipher-pass"}
    assert set(grid) == store | {"ghsci-backup-grid-pass"}


def test_each_backup_unit_stamps_the_file_its_freshness_is_judged_by() -> None:
    stamps = {
        Path(match).relative_to(bc.DEFAULT_STATE_DIR).as_posix()
        for unit in _BACKUP_UNITS
        for match in re.findall(
            r"^ExecStartPost=/usr/bin/touch (\S+)$", _unit(unit), re.M
        )
    }
    judged = {
        s for group in bc.STAMPS.values() for s in group if not s.startswith("drills/")
    }
    assert stamps == judged


def test_full_diff_and_check_have_timers_and_the_pre_switch_backup_does_not() -> None:
    assert "Sun" in _unit("ghsci-pg-backup-full.timer")
    assert "Mon..Sat" in _unit("ghsci-pg-backup-diff.timer")
    assert "/15" in _unit("ghsci-pg-archive-check.timer")
    assert not (_UNITS / "ghsci-pg-backup-incr.timer").exists()


def test_litestream_requires_the_same_volume_as_the_api() -> None:
    def mounts(name: str) -> list[str]:
        return re.findall(r"^RequiresMountsFor=(\S+)$", _unit(name), re.M)

    assert mounts("ghsci-litestream.service") == mounts("ghsci-api.service")
    assert mounts("ghsci-grid-backup.service") == mounts("ghsci-api.service")


# --- freshness ------------------------------------------------------------------------


def test_status_warns_when_backups_are_not_configured(tmp_path: Path) -> None:
    report = bc.status(tmp_path / "absent.env", tmp_path)
    assert report == {"configured": False, "level": "warn", "checks": {}}


def test_status_judges_each_kind_of_backup_against_its_thresholds(
    tmp_path: Path,
) -> None:
    env = tmp_path / "backup.env"
    env.write_text("x")
    now = time.time()

    def stamp(relative: str, age: float) -> None:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        os.utime(path, (now - age, now - age))

    stamp("pg/archive-check.ok", 600)  # fresh
    stamp("pg/backup-diff.ok", 30 * 3600)  # a nightly missed
    report = bc.status(env, tmp_path, now=now)
    levels = {k: v["level"] for k, v in report["checks"].items()}
    assert levels == {
        "recovery_point": "ok",
        "base_backup": "warn",
        "grid_files": "page",  # never copied
        "restore_drill": "warn",  # never drilled: loud, not a page
    }
    stamp("pg/archive-check.ok", 3 * 3600)  # past twice the RPO
    report = bc.status(env, tmp_path, now=now)
    assert report["checks"]["recovery_point"]["level"] == "page"
    assert report["level"] == "page"


# --- restoring ------------------------------------------------------------------------


def test_a_restored_cluster_replays_wal_through_the_credentials_wrapper() -> None:
    """pgBackRest's generated restore_command would call pgbackrest with no S3
    key under the postmaster; the rendered one uses the archive path's wrapper."""
    conf = bc.render_pgbackrest(_settings())
    option = next(ln for ln in conf.splitlines() if ln.startswith("recovery-option="))
    assert option == (
        "recovery-option=restore_command="
        f"{bc.WRAPPER} --credentials-dir /run/credentials/postgresql@17-main.service -- "
        '/usr/bin/pgbackrest --config=/etc/ghsci-backup/pgbackrest.conf --stanza=ghsci archive-get %f "%p"'
    )


def test_the_restore_config_cli_prints_no_secret(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = tmp_path / "backup.env"
    env.write_text("".join(f"{k}={v}\n" for k, v in _MINIMAL.items()))
    assert bc.main(["litestream-restore-config", "--env", str(env)]) == 0
    printed = capsys.readouterr().out
    assert "${LITESTREAM_AGE_IDENTITY}" in printed and "AGE-SECRET-KEY" not in printed


def _backup_run(tmp_path: Path, *args: str, missing: str = "") -> tuple[int, str, str]:
    """deploy/backup-run.sh with systemd-run, id and chgrp stubbed."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    record = tmp_path / "systemd-run.args"
    stubs = {
        "id": '[ "$1" = "-u" ] && { echo 0; exit 0; }; exec /usr/bin/id "$@"\n',
        "chgrp": "exit 0\n",
        # Records every argument on its own line, and the restore config it was
        # handed (deleted again when backup-run.sh exits).
        "systemd-run": (
            f'printf "%s\\n" "$@" > "{record}"\n'
            'for a in "$@"; do case "$a" in */ghsci-litestream-restore.*) '
            f'cp "$a" "{tmp_path}/restore-config.yml" ;; esac; done\n'
        ),
    }
    for name, body in stubs.items():
        (bindir / name).write_text("#!/usr/bin/env bash\n" + body)
        (bindir / name).chmod(0o755)
    wrapper = tmp_path / "with-backup-credentials"
    wrapper.write_text("#!/bin/sh\n")
    wrapper.chmod(0o755)
    credstore = tmp_path / "credstore"
    credstore.mkdir(exist_ok=True)
    for name in bc.CREDENTIALS:
        if name != missing:
            (credstore / name).write_text(f"SECRET-{name}")
    env_file = tmp_path / "backup.env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in _MINIMAL.items()))
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)

    proc = subprocess.run(
        ["bash", str(_DEPLOY / "backup-run.sh"), *args],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "GHSCI_CREDSTORE": str(credstore),
            "GHSCI_BACKUP_WRAPPER": str(wrapper),
            "GHSCI_BACKUP_ENV": str(env_file),
            "GHSCI_RUN_DIR": str(run_dir),
        },
    )
    argv = record.read_text() if record.exists() else ""
    return proc.returncode, argv, proc.stdout + proc.stderr


def test_pgbackrest_by_hand_runs_as_postgres_with_credentials(tmp_path: Path) -> None:
    rc, argv, out = _backup_run(tmp_path, "pgbackrest", "info")
    assert rc == 0, out
    lines = argv.splitlines()
    assert "User=postgres" in lines
    assert (
        f"LoadCredential=ghsci-backup-cipher-pass:{tmp_path}/credstore/ghsci-backup-cipher-pass"
        in lines
    )
    assert lines[-4:] == [
        "/usr/bin/pgbackrest",
        "--config=/etc/ghsci-backup/pgbackrest.conf",
        "--stanza=ghsci",
        "info",
    ]
    assert "SECRET-" not in argv, "a secret reached argv"


def test_a_litestream_restore_by_hand_carries_the_identity_as_a_credential(
    tmp_path: Path,
) -> None:
    rc, argv, out = _backup_run(
        tmp_path, "litestream", "restore", "-o", "/tmp/out", "/data/auth.sqlite"
    )
    assert rc == 0, out
    lines = argv.splitlines()
    assert "User=ghsci" in lines
    assert any(
        ln.startswith("LoadCredential=ghsci-backup-age-identity:") for ln in lines
    )
    assert lines[lines.index("/usr/bin/litestream") + 1] == "restore"
    config = (tmp_path / "restore-config.yml").read_text()
    assert "${LITESTREAM_AGE_IDENTITY}" in config and "SECRET-" not in config
    assert not list((tmp_path / "run").iterdir()), "the restore config is removed"


def test_the_wrapper_gives_rclone_the_passphrase_and_the_store_key(
    tmp_path: Path,
) -> None:
    """The passphrase as rclone takes it, read from stdin and never from argv."""
    rclone = tmp_path / "rclone"
    rclone.write_text(
        "#!/bin/bash\n"
        'if [ "$1 $2" = "obscure -" ]; then read -r p; echo "obscured-$p"; exit; fi\n'
        'echo "$* $RCLONE_CONFIG_GRID_PASSWORD $RCLONE_CONFIG_STORE_ACCESS_KEY_ID'
        ' $RCLONE_CONFIG_STORE_SECRET_ACCESS_KEY"\n'
    )
    rclone.chmod(0o755)
    for name in bc.CREDENTIALS:
        (tmp_path / name).write_text(name)

    def run() -> str:
        return subprocess.run(
            ["bash", str(_UNITS / "ghsci-with-backup-credentials.sh"), rclone, "copy"],
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": os.environ["PATH"], "CREDENTIALS_DIRECTORY": str(tmp_path)},
        ).stdout

    assert run().split() == [
        "copy",
        "obscured-ghsci-backup-grid-pass",
        "ghsci-backup-s3-key",
        "ghsci-backup-s3-secret",
    ]
    # With no passphrase, no password: rclone then refuses the encrypted remote.
    (tmp_path / "ghsci-backup-grid-pass").write_text("\n")
    assert "obscured" not in run()
    (tmp_path / "ghsci-backup-grid-pass").unlink()
    assert "obscured" not in run()


def test_the_grid_files_are_restored_by_hand_as_the_service_user(
    tmp_path: Path,
) -> None:
    rc, argv, out = _backup_run(tmp_path, "rclone", "copy", "grid:", "data:")
    assert rc == 0, out
    lines = argv.splitlines()
    assert "User=ghsci" in lines and "SECRET-" not in argv
    assert lines[-5:] == [
        "/usr/bin/rclone",
        f"--config={bc.RCLONE_CONF}",
        "copy",
        "grid:",
        "data:",
    ]
    other = tmp_path / "other"
    other.mkdir()
    rc, argv, out = _backup_run(
        other, "rclone", "copy", "grid:", "data:", missing="ghsci-backup-grid-pass"
    )
    assert rc != 0 and argv == ""
    assert "ghsci-backup-grid-pass is missing" in out


def test_a_missing_credential_is_named_before_anything_runs(tmp_path: Path) -> None:
    rc, argv, out = _backup_run(
        tmp_path, "pgbackrest", "info", missing="ghsci-backup-cipher-pass"
    )
    assert rc != 0
    assert "ghsci-backup-cipher-pass is missing" in out
    assert argv == ""


def test_credentials_this_user_cannot_look_at_are_missing_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """systemd's /etc/credstore is root's alone (0700): asking about a file in
    it as anyone else raises PermissionError, which a dry run by an operator
    (or a test) must report as missing, not crash on."""
    store = tmp_path / "credstore"
    store.mkdir()
    real_is_file = Path.is_file

    def denied(self: Path) -> bool:
        if self.parent == store:
            raise PermissionError(13, "Permission denied", str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", denied)
    assert bc.missing_credentials(store, purpose="restore") == list(bc.CREDENTIALS)
