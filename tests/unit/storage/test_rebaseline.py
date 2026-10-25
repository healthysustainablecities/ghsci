"""The safety property of ``ghsci.storage.rebaseline``, asserted directly.

The command exists to make an edited baseline recoverable without deleting the
operator's accounts. That is only worth having if it CANNOT delete them by
accident, so the test that matters most is the refusal: a table with rows in it
is never rebuilt, and the command says which table and how many rows.

The others cover the two ways it went wrong while being written, both of which
were silent:

* DDL ran outside a transaction, because Python's sqlite3 opens one for DML and
  not for DDL — so a failure half-way left the drops committed and the creates
  not;
* the DDL was compared and executed in the same whitespace-collapsed form, and
  these baselines are full of ``--`` comments, so collapsing folded a comment
  over the rest of the statement.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from ghsci.storage.sqlite import rebaseline
from ghsci.storage.sqlite.migrations import MigrationRunner
from ghsci.storage.sqlite.rebaseline import Store, apply, plan_for

pytestmark = pytest.mark.unit

_V1 = """
-- A commented baseline, like the real ones.
CREATE TABLE keeper (
    id    TEXT NOT NULL PRIMARY KEY,  -- the id
    stage TEXT NOT NULL
        CHECK (stage IN ('a', 'b', 'gone'))  -- note the trailing comment
) STRICT;

CREATE TABLE untouched (id TEXT NOT NULL PRIMARY KEY) STRICT;
CREATE INDEX ix_keeper_stage ON keeper (stage);
"""

#: The same edit this whole episode was about: a value dropped from a CHECK.
_V2 = _V1.replace("'a', 'b', 'gone'", "'a', 'b'")


def _store(tmp_path: Path, body: str) -> Store:
    migrations = tmp_path / "migrations"
    migrations.mkdir(exist_ok=True)
    (migrations / "0001_baseline.sql").write_text(body)
    return Store("test", tmp_path / "test.sqlite", migrations)


def _open(store: Store) -> sqlite3.Connection:
    con = sqlite3.connect(store.path)
    con.row_factory = sqlite3.Row
    return con


def _create(store: Store) -> None:
    con = _open(store)
    MigrationRunner(con).apply_directory(store.migrations)
    con.commit()
    con.close()


def test_an_untouched_database_reports_no_drift(tmp_path: Path) -> None:
    store = _store(tmp_path, _V1)
    _create(store)

    assert plan_for(store).clean


def test_a_table_with_rows_is_refused_and_named(tmp_path: Path) -> None:
    """The whole reason this command is safe to reach for."""

    store = _store(tmp_path, _V1)
    _create(store)
    con = _open(store)
    con.executemany(
        "INSERT INTO keeper (id, stage) VALUES (?, ?)", [("1", "a"), ("2", "b")]
    )
    con.commit()
    con.close()

    _store(tmp_path, _V2)  # the edit
    plan = plan_for(store)

    assert plan.refused
    assert plan.blocked == {"keeper": 2}


def test_a_quote_in_a_table_name_does_not_hide_its_rows(tmp_path: Path) -> None:
    """The row count reads the name from ``sqlite_master`` into SQL. Quoted raw,
    a ``"`` in it was a syntax error, which the count reads as "no table": zero
    rows, so the refusal above would wave the table through to a DROP."""

    v1 = _V1.replace("CREATE TABLE keeper", 'CREATE TABLE "kee""per"')
    v1 = v1.replace("ON keeper", 'ON "kee""per"')
    store = _store(tmp_path, v1)
    _create(store)
    con = _open(store)
    con.execute("""INSERT INTO "kee""per" (id, stage) VALUES ('1', 'a')""")
    con.commit()
    con.close()

    _store(tmp_path, v1.replace("'a', 'b', 'gone'", "'a', 'b'"))
    plan = plan_for(store)

    assert plan.refused
    assert plan.blocked == {'kee"per': 1}


def test_an_empty_table_is_rebuilt_and_the_checksum_moves(tmp_path: Path) -> None:
    store = _store(tmp_path, _V1)
    _create(store)
    _store(tmp_path, _V2)

    plan = plan_for(store)
    assert plan.rebuild == ["keeper"]
    assert not plan.refused
    apply(plan)

    con = _open(store)
    # The new CHECK is live: the value the edit removed is now rejected.
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO keeper (id, stage) VALUES ('1', 'gone')")
    con.execute("INSERT INTO keeper (id, stage) VALUES ('1', 'a')")
    # The index on the rebuilt table came back with it.
    assert con.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'ix_keeper_stage'"
    ).fetchone()
    con.close()

    # ...and the database opens again, which is the point.
    assert plan_for(store).clean
    con = _open(store)
    assert MigrationRunner(con).apply_directory(store.migrations) == []
    con.close()


def test_untouched_tables_keep_their_rows(tmp_path: Path) -> None:
    """Only what differs is rebuilt. A rebuild that took the whole database
    with it would be the reset this command exists to avoid."""

    store = _store(tmp_path, _V1)
    _create(store)
    con = _open(store)
    con.execute("INSERT INTO untouched (id) VALUES ('keep me')")
    con.commit()
    con.close()

    _store(tmp_path, _V2)
    apply(plan_for(store))

    con = _open(store)
    assert [row[0] for row in con.execute("SELECT id FROM untouched")] == ["keep me"]
    con.close()


def test_a_comment_only_edit_rebuilds_nothing(tmp_path: Path) -> None:
    """Drift, but not a schema difference — so the checksums move and no table
    is touched. Rebuilding on a reworded comment would make the safe path the
    risky one."""

    store = _store(tmp_path, _V1)
    _create(store)
    _store(tmp_path, _V1.replace("-- the id", "-- the identifier"))

    plan = plan_for(store)
    assert plan.drifted == ["0001_baseline.sql"]
    assert plan.rebuild == []
    apply(plan)

    assert plan_for(store).clean


def test_a_failed_rebuild_leaves_the_database_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DDL has to run inside an explicit transaction.

    Python's sqlite3 opens one for DML and not for DDL, so `with con:` around
    DROP/CREATE commits each statement as it runs — and a failure part-way
    leaves the drops applied and the creates missing. That is a destroyed
    database produced by the command that promises not to destroy one.
    """

    store = _store(tmp_path, _V1)
    _create(store)
    _store(tmp_path, _V2)

    plan = plan_for(store)
    assert plan.rebuild == ["keeper"]

    # Fail AFTER the drops and creates have been issued, which is the moment
    # that matters: everything before this point is already on the connection.
    def boom(_: Path) -> list[object]:
        raise sqlite3.OperationalError("injected")

    monkeypatch.setattr(rebaseline, "discover_migrations", boom)
    with pytest.raises(sqlite3.Error):
        apply(plan)
    monkeypatch.undo()  # the assertions below read the schema for real

    con = _open(store)
    # Still there, still the OLD definition — nothing half-applied.
    assert con.execute("SELECT 1 FROM sqlite_master WHERE name = 'keeper'").fetchone()
    con.execute("INSERT INTO keeper (id, stage) VALUES ('1', 'gone')")
    con.close()
    # The ledger did not move either, so the next open still reports drift
    # rather than silently accepting a database nobody reconciled.
    assert plan_for(store).drifted == ["0001_baseline.sql"]
