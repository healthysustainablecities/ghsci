"""Qualification is explicit, fail-closed and never emits driver secrets."""

from copy import deepcopy
from typing import Any

import pytest

pytest.importorskip("psycopg")

from ghsci_server.tools import postgres_qualification as tool  # noqa: E402


def _report() -> dict[str, Any]:
    return {
        "version": {"read_only": "on", "postgis": "3.6.4", "postgres_number": 180006},
        "role": dict.fromkeys(
            ("superuser", "bypass_rls", "create_database", "create_role"), False
        ),
        "schema_create": [],
        "relations": [
            {
                "kind": "p",
                "partition": False,
                "rls": True,
                "can_assume_owner": False,
                "direct_dml": True,
            },
            {
                "kind": "r",
                "partition": True,
                "rls": False,
                "can_assume_owner": False,
                "direct_dml": False,
            },
        ],
    }


def test_restricted_role_has_no_ownership_or_child_access() -> None:
    report = _report()
    before = deepcopy(report)
    assert tool.failures(report, restricted=True, postgres_major=18) == []
    assert report == before
    for field in ("superuser", "bypass_rls", "create_database", "create_role"):
        bad = deepcopy(report)
        bad["role"][field] = True
        assert tool.failures(bad, restricted=True, postgres_major=18)
    for field in ("can_assume_owner", "direct_dml"):
        bad = deepcopy(report)
        bad["relations"][1][field] = True
        assert tool.failures(bad, restricted=True, postgres_major=18)


def test_wrong_engine_missing_schema_and_readonly_are_not_certified() -> None:
    report = _report()
    report["version"] = {"read_only": "off", "postgis": None, "postgres_number": 170010}
    report["relations"] = []
    assert len(tool.failures(report, restricted=False, postgres_major=18)) == 4


def test_driver_error_is_redacted(monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setenv("TEST_QUALIFICATION_DSN", "secret-connection")
    monkeypatch.setattr(
        "sys.argv", ["qualification", "--dsn-env", "TEST_QUALIFICATION_DSN"]
    )

    def broken(*args: Any, **kwargs: Any) -> Any:
        assert kwargs["options"].startswith("-c default_transaction_read_only=on")
        raise tool.psycopg.OperationalError("password=secret-connection")

    monkeypatch.setattr(tool.psycopg, "connect", broken)
    assert tool.main() == 2
    assert "secret-connection" not in capsys.readouterr().out


def test_invalid_schema_is_an_argument_error(monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr("sys.argv", ["qualification", "--schema", "invalid-schema"])
    with pytest.raises(SystemExit) as exc:
        tool.main()
    assert exc.value.code == 2
    assert "Traceback" not in capsys.readouterr().err
