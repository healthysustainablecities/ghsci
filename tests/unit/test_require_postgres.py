"""GHSCI_REQUIRE_POSTGRES=1: a run that cannot reach Postgres fails, not skips.

Every Postgres leg skips without a DSN (tests/_support/backends.py), which is
right on a laptop and wrong in CI: there an unset repository variable or a
stopped cluster would turn the server edition's whole contract leg into skips,
and the run would stay green. CI sets the flag; the run then fails before any
test does, saying why.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests._support.backends import (
    POSTGRES_DSN_ENV,
    REQUIRE_POSTGRES_ENV,
    postgres_app_requirement_unmet,
    postgres_requirement_unmet,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_not_required_unless_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(REQUIRE_POSTGRES_ENV, raising=False)
    monkeypatch.setenv(POSTGRES_DSN_ENV, "")
    assert postgres_requirement_unmet() is None


def test_application_role_gate_requires_an_explicit_dsn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GHSCI_REQUIRE_POSTGRES_APP_DSN", "1")
    monkeypatch.delenv("GHSCI_TEST_POSTGRES_APP_DSN", raising=False)
    assert "not set" in str(postgres_app_requirement_unmet())
    monkeypatch.delenv("GHSCI_REQUIRE_POSTGRES_APP_DSN")
    assert postgres_app_requirement_unmet() is None


def test_required_without_a_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(REQUIRE_POSTGRES_ENV, "1")
    monkeypatch.setenv(POSTGRES_DSN_ENV, "")
    reason = postgres_requirement_unmet()
    assert reason is not None
    assert POSTGRES_DSN_ENV in reason and "not set" in reason


def test_required_with_a_server_that_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("psycopg")  # the server extra; without it the reason differs
    monkeypatch.setenv(REQUIRE_POSTGRES_ENV, "1")
    monkeypatch.setenv(
        POSTGRES_DSN_ENV, f"postgresql://127.0.0.1:{_closed_port()}/ghsci_test"
    )
    reason = postgres_requirement_unmet()
    assert reason is not None
    assert "cannot connect" in reason


def test_a_run_that_requires_postgres_without_one_stops_before_any_test() -> None:
    """The conftest wiring, end to end: pytest exits with a usage error and the
    reason, instead of collecting and skipping."""
    env = {**os.environ, REQUIRE_POSTGRES_ENV: "1", POSTGRES_DSN_ENV: ""}
    env.pop("PYTEST_XDIST_WORKER", None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:xdist",
            "tests/unit/test_require_postgres.py::test_not_required_unless_asked",
        ],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout
    assert f"{POSTGRES_DSN_ENV} is not set" in result.stdout + result.stderr
