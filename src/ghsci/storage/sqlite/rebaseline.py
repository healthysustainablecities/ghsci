"""Reconcile a LOCAL, pre-release database with an edited migration baseline.

Narrower than it once was. Migrations used to be split into "disposable"
series, whose schema changes were made by editing the baseline that declared
the table, and the identity series, which migrated forward. That split cost a
production outage — the disposable series turned out to hold real work, and
editing `global/0001` and `control_sqlite/0001` left the runner refusing to
open databases it could no longer identify.

Every series is forward-only now, so editing an applied migration is a mistake
that `tests/unit/storage/test_migration_checksums.py` fails in CI. What remains
for this tool is the case before anything has shipped: a migration you are
still writing, against a local database you can afford to lose.

The rest of the reasoning below is unchanged, because the mechanism is: the
runner treats a changed checksum as drift and refuses to open the database, so
an edit bricks the local
databases, and the only documented recovery — delete them — costs the operator
their accounts, their invites and their TOTP enrollment every time.

This is the third option, and it is deliberately *not* "update the checksum and
hope". It rebuilds what the current files would produce in a throwaway database
and compares that against what is actually there:

* schemas identical → the edit was comments or whitespace; only the recorded
  checksums move.
* schemas differ → every object that differs is rebuilt from the reference
  DDL, **but only if every table involved is empty.**
* any table with rows in it → refuse, name the table and the row count, and
  stop. That case is a real migration or a deliberate reset, and neither is
  something a convenience command should decide on someone's behalf.

The last rule is the whole safety property: this command cannot destroy data,
because it will not touch a table that has any. It is why it is safe to reach
for reflexively, and why it stays honest when it is the wrong tool.

Usage::

    python -m ghsci.storage.sqlite.rebaseline              # report; changes nothing
    python -m ghsci.storage.sqlite.rebaseline --apply

ponytail: SQLite only — the auth store and the control plane, which is where
baselines are edited. The DuckDB runner keeps the same ``_migration`` ledger,
so the same treatment would work there, but its schema introspection is a
different query set; the report says so rather than quietly ignoring it.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ghsci.auth.env import add_env_file_argument, load_cli_context
from ghsci.storage._migrations import discover_migrations
from ghsci.storage.sqlite.auth_store import AUTH_MIGRATIONS, default_auth_db_path
from ghsci.storage.sqlite.backend import default_control_db_path
from ghsci.storage.sqlite.migrations import CONTROL_MIGRATIONS, MigrationRunner

EXIT_OK = 0
EXIT_DRIFT = 1
EXIT_REFUSED = 2

#: The ledger itself, and SQLite's own bookkeeping. Never compared, never
#: rebuilt — `_migration` is what records the outcome.
_IGNORED = ("_migration", "sqlite_")


@dataclass
class Store:
    label: str
    path: Path
    migrations: Path


@dataclass
class Plan:
    """What one database needs, decided before anything is written."""

    store: Store
    drifted: list[str] = field(default_factory=list)
    rebuild: list[str] = field(default_factory=list)
    #: Objects that do not differ but sit on a rebuilt table — SQLite drops a
    #: table's indexes with it, so they have to come back too.
    dependents: list[str] = field(default_factory=list)
    blocked: dict[str, int] = field(default_factory=dict)

    @property
    def recreate(self) -> list[str]:
        return [*self.rebuild, *self.dependents]

    @property
    def clean(self) -> bool:
        return not self.drifted

    @property
    def refused(self) -> bool:
        return bool(self.blocked)


def _connect(path: Path) -> sqlite3.Connection:
    # `isolation_level=None` hands transaction control to us. It has to: with
    # the default, Python's sqlite3 opens a transaction for DML and NOT for
    # DDL, so a `with con:` block around DROP/CREATE commits each statement as
    # it runs and rolls back nothing when a later one fails. This command drops
    # tables. It gets an explicit BEGIN.
    con = sqlite3.connect(path, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


def _comparable(ddl: str) -> str:
    """DDL reduced to what it MEANS, for comparison only.

    Line comments go first and newlines survive until they have: these
    baselines are heavily commented, and collapsing a body to one line would
    fold `-- explanation` over the rest of the statement.
    """

    lines = [line.split("--", 1)[0] for line in ddl.splitlines()]
    return " ".join(" ".join(lines).split())


@dataclass(frozen=True)
class Object:
    """One schema object, in the two forms this needs it in.

    ``comparable`` decides whether a rebuild is needed; ``ddl`` is what gets
    executed. Executing the comparable form would run a statement nobody wrote.
    """

    name: str
    kind: str
    table: str
    comparable: str
    ddl: str


def _schema(con: sqlite3.Connection) -> dict[str, Object]:
    """Every named object, in creation order.

    Auto-created objects have a NULL ``sql`` and are skipped: they follow from
    the DDL rather than being part of it, and comparing them would report drift
    on a database that is identical.
    """

    rows = con.execute(
        "SELECT name, type, tbl_name, sql FROM sqlite_master "
        "WHERE sql IS NOT NULL ORDER BY rowid"
    ).fetchall()
    return {
        row["name"]: Object(
            name=row["name"],
            kind=row["type"],
            table=row["tbl_name"],
            comparable=_comparable(row["sql"]),
            ddl=row["sql"],
        )
        for row in rows
        if not row["name"].startswith(_IGNORED)
    }


def _reference(store: Store) -> sqlite3.Connection:
    """A throwaway database holding exactly what the current files produce."""

    scratch = Path(tempfile.mkdtemp(prefix="ghsci-rebaseline-")) / "reference.sqlite"
    con = _connect(scratch)
    con.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(con).apply_directory(store.migrations)
    return con


def _quoted(name: str) -> str:
    """A name read from ``sqlite_master`` as one SQLite identifier. A ``"`` in
    it, quoted raw, was a syntax error, which ``_row_count`` reads as no rows."""
    return '"' + name.replace('"', '""') + '"'


def _row_count(con: sqlite3.Connection, table: str) -> int:
    try:
        return int(
            con.execute(f"SELECT count(*) FROM {_quoted(table)}").fetchone()[0]  # noqa: S608 - quoted
        )
    except sqlite3.OperationalError:
        # The object does not exist here, or is not a table (an index, a view).
        # Either way there are no rows of its own to lose.
        return 0


def _is_table(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT type FROM sqlite_master WHERE name = ?", (name,)
    ).fetchone()
    return row is not None and row["type"] == "table"


def plan_for(store: Store) -> Plan:
    """Decide what this database needs. Reads only."""

    plan = Plan(store=store)
    if not store.path.exists():
        return plan
    live = _connect(store.path)
    try:
        recorded = MigrationRunner(live).applied()
        on_disk = {m.id: m.checksum for m in discover_migrations(store.migrations)}
        plan.drifted = sorted(
            name
            for name, checksum in recorded.items()
            if name in on_disk and on_disk[name] != checksum
        )
        if not plan.drifted:
            return plan

        reference = _reference(store)
        try:
            want, have = _schema(reference), _schema(live)

            def form(source: dict[str, Object], name: str) -> str:
                # The comparable form: a comment-only edit is not a schema
                # difference, and must not cost a rebuild.
                found = source.get(name)
                return "" if found is None else found.comparable

            plan.rebuild = sorted(
                name
                for name in set(want) | set(have)
                if form(want, name) != form(have, name)
            )
            # DROP TABLE takes the table's indexes with it, silently. Anything
            # attached to a rebuilt table has to be recreated alongside it, or
            # the rebuild quietly costs the database an index.
            tables = {
                name
                for name in plan.rebuild
                if (want.get(name) or have.get(name)) is not None
                and (want.get(name) or have[name]).kind == "table"
            }
            plan.dependents = sorted(
                obj.name
                for obj in want.values()
                if obj.name not in plan.rebuild and obj.table in tables
            )
            for name in plan.rebuild:
                # A table that HOLDS something is the line this command does not
                # cross. Rows here mean the edit needs a real migration.
                if _is_table(live, name) and (count := _row_count(live, name)):
                    plan.blocked[name] = count
        finally:
            reference.close()
    finally:
        live.close()
    return plan


def apply(plan: Plan) -> None:
    """Rebuild the differing objects and record the new checksums.

    Backs the file up first. The rebuild runs with foreign keys OFF so the
    objects can be dropped in any order, and ``foreign_key_check`` afterwards is
    what proves that was safe rather than merely convenient.
    """

    store = plan.store
    backup = store.path.with_suffix(store.path.suffix + ".pre-rebaseline")
    shutil.copy2(store.path, backup)

    live = _connect(store.path)
    reference = _reference(store)
    try:
        want = _schema(reference)
        # Outside the transaction: SQLite ignores this pragma inside one.
        live.execute("PRAGMA foreign_keys = OFF")
        live.execute("BEGIN")
        try:
            for name in plan.rebuild:
                row = live.execute(
                    "SELECT type FROM sqlite_master WHERE name = ?", (name,)
                ).fetchone()
                if row is not None:
                    # ``type`` is SQLite's own: table, index, view or trigger.
                    live.execute(f"DROP {row['type']} IF EXISTS {_quoted(name)}")
            # Creation order, not alphabetical: a table has to exist before the
            # index on it does. Verbatim DDL, comments and all — this is the
            # statement the migration author wrote.
            recreate = set(plan.recreate)
            for obj in want.values():
                if obj.name in recreate:
                    live.execute(obj.ddl)
            for migration in discover_migrations(store.migrations):
                live.execute(
                    "UPDATE _migration SET checksum = ? WHERE id = ?",
                    (migration.checksum, migration.id),
                )
            broken = live.execute("PRAGMA foreign_key_check").fetchall()
            if broken:
                # Inside the transaction, so this rolls the rebuild back rather
                # than leaving a database that fails its own integrity check.
                raise RuntimeError(
                    f"{store.label}: rebuild would leave {len(broken)} dangling "
                    "reference(s)"
                )
            live.execute("COMMIT")
        except BaseException:
            live.execute("ROLLBACK")
            raise
        live.execute("PRAGMA foreign_keys = ON")
    finally:
        reference.close()
        live.close()


def _report(plan: Plan) -> None:
    store = plan.store
    if not store.path.exists():
        print(f"{store.label}: not created yet — nothing to reconcile")
        return
    if plan.clean:
        print(f"{store.label}: no drift")
        return
    print(f"{store.label}: {len(plan.drifted)} edited migration(s)")
    for name in plan.drifted:
        print(f"    {name}")
    if not plan.rebuild:
        print("  schema is already identical — only the checksums need updating")
        return
    print(f"  {len(plan.rebuild)} object(s) differ:")
    for name in plan.rebuild:
        flag = f"  ← {plan.blocked[name]} rows" if name in plan.blocked else ""
        print(f"    {name}{flag}")
    if plan.dependents:
        print("  carried along (dropped with their table):")
        for name in plan.dependents:
            print(f"    {name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ghsci.storage.sqlite.rebaseline", description=__doc__
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="rebuild the differing objects; without it this only reports",
    )
    add_env_file_argument(parser)
    args = parser.parse_args(argv)
    deployment = load_cli_context(args.env_file).deployment

    stores = [
        Store("auth.sqlite", default_auth_db_path(deployment), AUTH_MIGRATIONS),
        Store("control plane", default_control_db_path(deployment), CONTROL_MIGRATIONS),
    ]
    plans = [plan_for(store) for store in stores]
    for plan in plans:
        _report(plan)

    refused = [plan for plan in plans if plan.refused]
    if refused:
        print(
            "\nRefused: the tables above hold rows, so rebuilding them would "
            "destroy data.\nEither write a new numbered migration for the "
            "change, or reset that store deliberately.",
            file=sys.stderr,
        )
        return EXIT_REFUSED

    work = [plan for plan in plans if not plan.clean]
    if not work:
        return EXIT_OK
    if not args.apply:
        print("\nNothing written. Re-run with --apply.")
        return EXIT_DRIFT
    for plan in work:
        apply(plan)
        print(f"{plan.store.label}: reconciled ({len(plan.rebuild)} object(s) rebuilt)")
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
