"""The auto_explain profiles stay safe for a database that binds huge arrays.

GHSCI binds arrays of millions of UUIDs, geometries and JSON documents, so a
logged parameter value would flood the log and copy project data into it; and a
setting changed cluster-wide would also log CI's certification database. And a
preload list that names a library which does not load stops every new session
in the database from starting, so `apply` proves a session still starts and
restores the previous list if not.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "postgres-auto-explain.sh"


def _profile(name: str) -> dict[str, str]:
    match = re.search(rf"^{name}=\((.*?)^\)", _SCRIPT.read_text(), re.S | re.M)
    assert match is not None, name
    return dict(
        item.split("=", 1) for item in re.findall(r'"auto_explain\.([^"]+)"', match[1])
    )


@pytest.mark.unit
def test_parameter_values_are_never_logged() -> None:
    for name in ("PERMANENT", "DIAGNOSTIC"):
        profile = _profile(name)
        assert profile["log_parameter_max_length"] == "0", name
        assert profile["log_format"] == "json", name


@pytest.mark.unit
def test_permanent_profile_is_a_cheap_tripwire() -> None:
    profile = _profile("PERMANENT")
    assert profile["log_analyze"] == "off"
    assert int(profile["log_min_duration"]) >= 60_000


@pytest.mark.unit
def test_diagnostic_profile_skips_per_node_timing() -> None:
    profile = _profile("DIAGNOSTIC")
    assert profile["log_analyze"] == "on"
    assert profile["log_timing"] == "off"
    # `remove` resets the permanent keys, so both profiles must set the same.
    assert profile.keys() == _profile("PERMANENT").keys()


@pytest.mark.unit
def test_the_script_never_changes_cluster_wide_settings() -> None:
    code = "\n".join(
        line
        for line in _SCRIPT.read_text().splitlines()
        if not line.lstrip().startswith("#")
    )
    assert "ALTER SYSTEM" not in code
    assert "shared_preload_libraries" not in code


def _apply_with_stub_psql(
    tmp_path: Path, *, db_list: str, connects: bool
) -> tuple[int, str]:
    """Runs the script's own `apply permanent` with psql stubbed out; returns
    its exit status and every statement it sent."""
    text = _SCRIPT.read_text()
    text = re.sub(
        r'^if \[ "\$\(id -u\)" -ne 0 \]; then\n.*?^fi\n', "", text, flags=re.S | re.M
    )
    text = text[: text.index('\ncase "${1:-}" in')]
    log = tmp_path / "sql.log"
    log.touch()
    script = f"""{text}
psql_admin() {{
    echo "$*" >> {log}
    case "$*" in *pg_db_role_setting*) echo '{db_list}' ;; esac
}}
psql_db() {{
    echo "$*" >> {log}
    case "$*" in *"SELECT 1"*) return {0 if connects else 1} ;; esac
}}
apply permanent
"""
    proc = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60
    )
    return proc.returncode, log.read_text()


@pytest.mark.unit
def test_preload_list_is_one_literal_per_library(tmp_path: Path) -> None:
    """A single 'a,b' literal names one library called "a,b" (PostgreSQL 17
    then refuses every new session in the database)."""
    status, sql = _apply_with_stub_psql(
        tmp_path, db_list="pg_stat_statements", connects=True
    )
    assert status == 0, sql
    assert "SET session_preload_libraries = 'pg_stat_statements', 'auto_explain'" in sql


@pytest.mark.unit
def test_a_preload_list_that_stops_sessions_is_restored(tmp_path: Path) -> None:
    status, sql = _apply_with_stub_psql(
        tmp_path, db_list="pg_stat_statements", connects=False
    )
    assert status == 1
    assert sql.splitlines()[-1].endswith(
        "SET session_preload_libraries = 'pg_stat_statements'"
    )
    assert "auto_explain.log_min_duration" not in sql


_SYSTEMD_RUN = """#!/usr/bin/env bash
# Reads EnvironmentFile and runs the command, as systemd does.
while [ "$1" != sh ]; do
    case "$1" in
    --uid=*) export AS="${1#--uid=}" ;;
    EnvironmentFile=*) set -a; . "${1#EnvironmentFile=}"; set +a ;;
    esac
    shift
done
exec "$@"
"""


def _verify_with_env(tmp_path: Path, env_file: str) -> tuple[int, str]:
    """Runs the script's own `verify` against this .env, with a psql that echoes
    the permanent profile back and names the user and DSN it was given."""
    (tmp_path / ".env").write_text(env_file)
    answers = "\n".join(
        f"""*"'auto_explain.{key}'"*) echo '{value}' ;;"""
        for key, value in _profile("PERMANENT").items()
    )
    stubs = {
        "systemd-run": _SYSTEMD_RUN,
        "psql": f"""#!/usr/bin/env bash
case "$*" in
{answers}
*pg_stat_activity*) echo "asked $1 as $AS" ;;
esac
""",
        "id": "#!/usr/bin/env bash\necho 0\n",
    }
    for name, body in stubs.items():
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    proc = subprocess.run(
        ["bash", str(_SCRIPT), "verify"],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GHSCI_APP_DIR": str(tmp_path),
            "GHSCI_PG_LOG_DIR": str(tmp_path),
        },
    )
    return proc.returncode, proc.stdout + proc.stderr


@pytest.mark.unit
@pytest.mark.parametrize(
    ("env_file", "dsn"),
    [
        # As production has it: no APP_DSN, and an escaped ampersand.
        (
            "GHSCI_STORAGE__DSN=postgresql:///db?host=/run/pg\\&port=1\n",
            "postgresql:///db?host=/run/pg&port=1",
        ),
        ("GHSCI_STORAGE__DSN=owner\nGHSCI_STORAGE__APP_DSN=app\n", "app"),
    ],
)
def test_verify_asks_as_the_application_connects(
    tmp_path: Path, env_file: str, dsn: str
) -> None:
    status, out = _verify_with_env(tmp_path, env_file)
    assert status == 0, out
    assert f"asked {dsn} as ghsci\n" in out
    assert "the permanent profile is in effect" in out


@pytest.mark.unit
def test_verify_says_when_there_is_no_dsn(tmp_path: Path) -> None:
    status, out = _verify_with_env(tmp_path, "OTHER=1\n")
    assert status != 0
    assert "GHSCI_STORAGE__DSN: not set in .env" in out
