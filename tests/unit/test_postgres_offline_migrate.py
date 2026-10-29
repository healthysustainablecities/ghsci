"""The offline migration credential is explicit and driver failures redact it."""

from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("psycopg")
from ghsci_server.tools import migrate


def test_offline_migrator_uses_only_the_named_credential(monkeypatch: Any) -> None:
    calls = []
    monkeypatch.setattr(
        "sys.argv",
        ["migrate", "--dsn-env", "TEST_MIGRATION_SECRET", "--schema", "isolated"],
    )
    monkeypatch.setenv("TEST_MIGRATION_SECRET", "offline-secret")
    monkeypatch.setattr(
        migrate,
        "PostgresBackend",
        lambda **kwargs: (
            calls.append(kwargs),
            SimpleNamespace(close=lambda: calls.append("closed")),
        )[1],
    )
    migrate.main()
    assert calls == [
        dict(dsn="offline-secret", schema="isolated", min_size=1, max_size=1),
        "closed",
    ]


def test_offline_migrator_does_not_print_driver_secrets(
    monkeypatch: Any, capsys: Any
) -> None:
    monkeypatch.setattr("sys.argv", ["migrate", "--dsn-env", "TEST_MIGRATION_SECRET"])
    monkeypatch.setenv("TEST_MIGRATION_SECRET", "offline-secret")

    def fail(**kwargs: Any) -> Any:
        raise migrate.psycopg.OperationalError("password=offline-secret")

    monkeypatch.setattr(migrate, "PostgresBackend", fail)
    with pytest.raises(SystemExit) as exc:
        migrate.main()
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert "offline-secret" not in output.out + output.err


@pytest.mark.parametrize(
    "argv",
    [
        ["migrate", "--schema", "invalid-name"],
        ["migrate", "--dsn-env", "UNSET_MIGRATION_SECRET"],
    ],
)
def test_offline_migrator_rejects_bad_arguments(
    monkeypatch: Any, argv: list[str]
) -> None:
    monkeypatch.delenv("UNSET_MIGRATION_SECRET", raising=False)
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as exc:
        migrate.main()
    assert exc.value.code == 2
