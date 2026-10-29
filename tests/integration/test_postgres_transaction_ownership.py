"""A unit of work may reuse only its owner's pool, even in nested contexts."""

from pathlib import Path

import pytest

from ghsci.principal import acting_as
from tests._support.backends import open_backend


def test_independent_backends_keep_transactions_and_principals(tmp_path: Path) -> None:
    with (
        open_backend("postgres", tmp_path / "a") as a,
        open_backend("postgres", tmp_path / "b") as b,
    ):
        ca, cb = a._connections, b._connections
        for owner in (ca, cb):
            with owner.connection() as conn:
                conn.execute("CREATE TABLE transaction_probe (n integer)")

        with pytest.raises(RuntimeError, match="outer rollback"), acting_as("alice"):
            with ca.unit_of_work():
                assert ca.in_unit_of_work and not cb.in_unit_of_work
                with ca.connection() as first:
                    first.execute("INSERT INTO transaction_probe VALUES (1)")
                    schema_a = first.execute("SELECT current_schema()").fetchone()[0]
                with acting_as("bob"), cb.unit_of_work():
                    with cb.connection() as second:
                        assert second is not first
                        assert (
                            second.execute("SELECT current_schema()").fetchone()[0]
                            != schema_a
                        )
                        assert (
                            second.execute(
                                "SELECT current_setting('ghsci.principal')"
                            ).fetchone()[0]
                            == "bob"
                        )
                        second.execute("INSERT INTO transaction_probe VALUES (2)")
                    # A -> B -> A must return A's transaction, not B's.
                    with ca.unit_of_work(), ca.connection() as again:
                        assert again is first
                        assert (
                            again.execute(
                                "SELECT current_setting('ghsci.principal')"
                            ).fetchone()[0]
                            == "alice"
                        )
                    with pytest.raises(ValueError, match="savepoint"):
                        with cb.unit_of_work(), cb.connection() as nested:
                            nested.execute("INSERT INTO transaction_probe VALUES (3)")
                            raise ValueError("savepoint")
                assert not cb.in_unit_of_work
                raise RuntimeError("outer rollback")

        assert not ca.in_unit_of_work and not cb.in_unit_of_work
        for owner, expected in ((ca, []), (cb, [(2,)])):
            with owner.connection() as conn:
                assert (
                    conn.execute("SELECT n FROM transaction_probe").fetchall()
                    == expected
                )
                assert conn.execute(
                    "SELECT current_setting('ghsci.principal', true)"
                ).fetchone()[0] in (None, "")
