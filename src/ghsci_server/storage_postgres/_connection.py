"""Pool, schema bootstrap and per-connection setup for the Postgres adapter.

The DuckDB edition opens a file and holds one connection behind a process-global
lock, because that is what an embedded single-writer engine allows. Nothing here
mirrors that. A pool with real concurrent transactions is the reason the server
edition exists (ADR 0008: "The value of Postgres on the managed server is not
multi-tenancy. It is removing the single-writer ceiling").
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from importlib import resources
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.string import TextBinaryLoader, TextLoader
from psycopg_pool import ConnectionPool

from ghsci.performance import current_task_performance
from ghsci.principal import current_principal
from ghsci.storage._migrations import (
    MigrationChecksumMismatch,
    MigrationError,
    discover_migrations,
)

_log = logging.getLogger(__name__)

# The advisory-lock key `drop` serialises on. Any constant will do: it only has to
# be the same in every process that drops schemas on one database.
_DROP_LOCK = 0x6768736369

_MIGRATIONS = (
    "0001_orchestration.sql",
    "0002_project.sql",
    "0003_feature_pagination.sql",
    "0004_drop_unused_ingestion_run_indexes.sql",
    "0005_run_launcher_lock.sql",
    "0006_rls_roles_policies.sql",
    "0007_snapshot_version_unique.sql",
    "0008_drop_dataset_preset.sql",
    "0009_indicator_result_generations.sql",
    "0010_provenance_side_tables.sql",
    "0011_partition_curated_by_project.sql",
    "0012_index_fillfactor.sql",
    "0013_partition_autovacuum.sql",
    "0014_indicator_result_without_feature_fk.sql",
    "0015_scoped_partition_statistics.sql",
    "0016_current_cell_key_unique.sql",
    "0017_pin_implicit_draft_aggregation.sql",
    "0018_pin_implicit_draft_defaults.sql",
    "0019_grid_pyramid.sql",
    "0020_scrub_gtfs_secret.sql",
    "0021_loader_artifact_proof.sql",
    "0022_partition_access.sql",
    "0023_scoped_partition_creation.sql",
    "0024_runtime_maintenance.sql",
    "0025_pin_legacy_defaults.sql",
    "0026_drop_grid_pyramid.sql",
    "0027_grid_layers.sql",
    "0028_generation_grid.sql",
)


class _RecordingCursor(psycopg.Cursor[Any]):
    """Counts statements into the bound ``TaskPerformanceRecorder``, mirroring
    what the DuckDB threadsafe wrapper records. Installed as the connection's
    ``cursor_factory`` so both ``conn.execute`` and explicit cursors go through
    it. Per-statement ``wait_seconds`` stays 0 — server-side queueing happens
    inside execute — while POOL checkout wait is measured at the checkout seam
    (``PostgresConnections._checked_out``) and attributed as wait time."""

    def execute(self, *args: Any, **kwargs: Any) -> _RecordingCursor:
        recorder = current_task_performance()
        # The pool's checkout health probe is `conn.execute("")` — a real round
        # trip, but not a statement the task ran; counting it would add one
        # phantom statement per checkout.
        if recorder is None or (args and args[0] == ""):
            super().execute(*args, **kwargs)
            return self
        started = time.perf_counter()
        try:
            super().execute(*args, **kwargs)
            return self
        finally:
            recorder.record_db(
                wait_seconds=0.0,
                execute_seconds=time.perf_counter() - started,
            )

    def executemany(self, *args: Any, **kwargs: Any) -> None:
        # The task bulk inserts (tasks, catalog sync, scenario deltas) go
        # through executemany; without this override they were invisible to
        # the recorder — statement counts and DB time both undercounted.
        recorder = current_task_performance()
        if recorder is None:
            super().executemany(*args, **kwargs)
            return
        started = time.perf_counter()
        try:
            super().executemany(*args, **kwargs)
        finally:
            recorder.record_db(
                wait_seconds=0.0,
                execute_seconds=time.perf_counter() - started,
            )


# A schema name reaches SQL by interpolation in a few places that cannot take a
# parameter (CREATE SCHEMA, search_path). psycopg.sql.Identifier quotes them, but
# the adapter also builds the three derived names by concatenation, so the base
# name is validated once here rather than trusted at each use. ``\Z``, not ``$``:
# ``$`` also matches before a trailing newline, and the migrations render the
# name unquoted.
_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,48}\Z")


def validate_schema_name(schema: str) -> str:
    if not _SCHEMA_RE.match(schema):
        raise ValueError(
            f"invalid Postgres schema name {schema!r}: expected lowercase letters, "
            "digits and underscores, starting with a letter or underscore"
        )
    return schema


def schema_names(base: str) -> dict[str, str]:
    """The four schemas one deployment owns.

    ADR 0008 D1 puts every project in one shared schema, so these are per
    DEPLOYMENT, never per project. They are derived from one base name rather
    than being fixed at `catalog`/`curated`/`serving` for a single reason worth
    stating: a contract test needs the isolation a per-test DuckDB file gives it
    for free, and a fixed name cannot be created twice on one server.
    """
    validate_schema_name(base)
    return {
        "global": base,
        "catalog": f"{base}_catalog",
        "curated": f"{base}_curated",
        "serving": f"{base}_serving",
    }


def _render(text: str, names: dict[str, str]) -> str:
    for token, name in names.items():
        text = text.replace(f"@{token}@", name)
    return text


#: The runtime pool role migration 0006 mints. Named here because the runner
#: has to reason about it: 0006's header promises that "role provisioning stays
#: a deploy step", but its body runs `CREATE ROLE ghsci_app` unconditionally,
#: and Postgres checks the CREATEROLE privilege BEFORE existence — so a
#: least-privileged migrator gets 42501 even on a cluster where the role is
#: already there, which 0006's handler (duplicate_object, unique_violation)
#: does not catch. Confirmed on the PG17 production cluster and on the CI
#: database, which had to be worked around with `ALTER ROLE ... CREATEROLE`.
#:
#: 0006 is checksum-locked history and cannot be edited, and a later migration
#: cannot help a FRESH database because 0006 runs first. So the runner drops
#: the block when the role it would create already exists — the one condition
#: under which executing it can only ever have been a no-op anyway.
_APP_ROLE = "ghsci_app"

#: The whole `DO $$ ... END $$;` block, matched by the statement inside it. The
#: inner handler ends `END;`, so the non-greedy tail stops at the block's own
#: terminator. Safe to pin this tightly: the file it matches is immutable.
_ROLE_CREATION_BLOCK = re.compile(
    r"DO \$\$.*?CREATE ROLE " + _APP_ROLE + r"\b.*?END \$\$;\n", re.DOTALL
)


def _skip_provisioned_role_creation(
    conn: psycopg.Connection[Any], sql_text: str
) -> str:
    """Drop 0006's `CREATE ROLE` block when the role is already provisioned.

    Leaves every other migration untouched, and leaves 0006 itself untouched on
    the deployments that do let the migrator create roles — there, the block
    still creates it, still under its own advisory lock. Only when the role
    exists is the statement removed, so the runner never skips work that was
    going to have an effect.

    Raises rather than letting Postgres refuse mid-migration when the role is
    absent AND the migrator cannot create one: "permission denied to create
    role" out of a 200-line file names neither the role nor the fix.
    """

    if _ROLE_CREATION_BLOCK.search(sql_text) is None:
        return sql_text
    row = conn.execute(
        "SELECT rolsuper OR rolcreaterole, "
        "EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s) "
        "FROM pg_roles WHERE rolname = CURRENT_USER",
        (_APP_ROLE,),
    ).fetchone()
    if row is None:  # pragma: no cover - CURRENT_USER is always in pg_roles
        return sql_text
    may_create, provisioned = bool(row[0]), bool(row[1])
    if provisioned:
        return _ROLE_CREATION_BLOCK.sub("", sql_text, count=1)
    if not may_create:
        raise MigrationError(
            f"the role running migrations cannot create the {_APP_ROLE!r} "
            "runtime role, and it does not exist yet. Either provision it once "
            f"per cluster as a privileged role (CREATE ROLE {_APP_ROLE} "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS LOGIN) and re-run "
            "this bootstrap, or grant the migrator CREATEROLE."
        )
    return sql_text


class PostgresConnections:
    """Owns the pool and everything that must be true of every connection."""

    def __init__(
        self,
        dsn: str,
        schema: str,
        *,
        min_size: int,
        max_size: int,
        application_name: str = "ghsci",
        idle_in_transaction_timeout_s: int = 300,
        statement_timeout_s: int = 0,
        tile_statement_timeout_s: float = 0.0,
        timeout_s: float = 30.0,
        app_dsn: str | None = None,
        migrate_on_start: bool = True,
        runtime_role: str | None = None,
    ) -> None:
        # The privileged DSN bootstraps (DDL needs ownership); the pool and
        # the liveness connection use the runtime DSN when one is set —
        # migrator/runtime role separation (migration 0006's ghsci_app).
        self._dsn = dsn
        self._migrate_on_start = migrate_on_start
        self._runtime_role = runtime_role or (
            "ghsci_app" if app_dsn is not None else None
        )
        if self._runtime_role not in (None, "ghsci_app", "ghsci_maintenance"):
            raise ValueError("Unknown PostgreSQL runtime role")
        # A transaction belongs to this pool AND this execution context. A
        # module-global ContextVar would lend another backend our connection.
        self._active: ContextVar[psycopg.Connection[Any] | None] = ContextVar(
            "ghsci_postgres_unit_of_work", default=None
        )
        self._app_dsn = app_dsn or dsn
        self._names = schema_names(schema)
        self._application_name = application_name
        self._idle_in_transaction_timeout_s = idle_in_transaction_timeout_s
        self._statement_timeout_s = statement_timeout_s
        self._tile_statement_timeout_s = tile_statement_timeout_s
        self._timeout_s = timeout_s
        # Connections checked out right now, so a cancel can reach the
        # statements running on them (`cancel_running`).
        self._in_use: set[psycopg.Connection[Any]] = set()
        self._in_use_lock = threading.Lock()
        self._enum_oids: tuple[int, ...] = ()
        # Resolved from the server in open(): PostGIS puts `geometry` in whatever
        # schema it was installed into, and a search_path holding only this
        # deployment's schemas cannot see the type at all. Assuming `public`
        # would work here and fail on a cluster that installed it elsewhere.
        self._extension_schema = "public"
        self._pool = ConnectionPool(
            self._app_dsn,
            min_size=min_size,
            max_size=max_size,
            # Set at connect rather than in `configure`, so a connection is
            # attributable in `pg_stat_activity` from the moment it exists —
            # including one that dies during setup, which is exactly the one
            # worth identifying.
            kwargs={"application_name": application_name},
            # Every connection in the pool must agree on where the tables are and
            # on how enum columns decode. Doing it in `configure` rather than at
            # each checkout means it happens once per physical connection, and a
            # connection that fails setup never enters the pool.
            configure=self._configure,
            # How long a caller blocks for a free connection — the configured
            # knob (`pool.timeout_s`), which was previously never wired.
            timeout=timeout_s,
            # A connection broken while idle (server restart, network cut) is
            # detected and replaced AT CHECKOUT instead of surfacing to the
            # caller; the replacement runs `configure` like any new one. The
            # probe is an empty-statement round trip, which the recording
            # cursor deliberately does not count.
            check=ConnectionPool.check_connection,
            open=False,
        )

    # -- lifecycle ---------------------------------------------------

    def open(self) -> None:
        # Everything the pool's `configure` hook depends on happens FIRST, on
        # one direct connection: the PostGIS schema probe (search_path), the
        # schema bootstrap (the enums must exist), and enum-OID discovery
        # (the loaders must know them). Only then does the pool open, so the
        # very first pooled connection is fully configured — there is no
        # "reconfigure the early ones" step to get wrong.
        setup_dsn = self._dsn if self._migrate_on_start else self._app_dsn
        with psycopg.connect(setup_dsn) as setup:
            found = setup.execute(
                "SELECT extnamespace::regnamespace::text FROM pg_extension "
                "WHERE extname = 'postgis'"
            ).fetchone()
            if found is not None:
                self._extension_schema = str(found[0])
            if self._migrate_on_start:
                self._bootstrap(setup)
            else:
                setup.commit()
                self._verify_migrations(setup)
            self._load_enum_oids(setup)
            if setup_dsn == self._app_dsn:
                self._check_runtime_role(setup)
        if setup_dsn != self._app_dsn:
            with psycopg.connect(self._app_dsn) as runtime:
                self._check_runtime_role(runtime)
        self._pool.open(wait=True, timeout=self._timeout_s)
        # The process's liveness token: a random 64-bit key locked as a SESSION
        # advisory lock on a connection of its own, held for the process's
        # whole lifetime. On a DEDICATED connection, never the pool — a pooled
        # connection is recycled, and a session lock that outlives its checkout
        # is exactly the kind of leak advisory locks are notorious for.
        # Postgres releases session locks on disconnect, kill -9 included, so
        # `pg_locks` holding this key IS the evidence this process is alive —
        # the role the baseline's `flock` sidecars play. Runs opened by this
        # process are stamped with the key; reconciliation sweeps only rows
        # whose key nobody holds.
        #
        # Exception-safe: from here on this object owns an open pool, so a
        # failure to establish liveness must close it — a crash-looping
        # startup otherwise leaks `max_size` server connections per attempt.
        try:
            self._liveness_conn = psycopg.connect(
                self._app_dsn,
                autocommit=True,
                application_name=f"{self._application_name}-liveness",
            )
            key_row = self._liveness_conn.execute(
                "SELECT key FROM (SELECT (random() * 9223372036854775807)::bigint "
                "AS key) k WHERE pg_try_advisory_lock(k.key)"
            ).fetchone()
            if key_row is None:  # pragma: no cover - a random 64-bit collision
                raise RuntimeError("could not acquire a launcher liveness lock")
            self._launcher_lock_key = int(key_row[0])
        except BaseException:
            self.close()
            raise

    @property
    def launcher_lock_key(self) -> int:
        """This process's liveness token, for stamping the rows it launches."""
        return self._launcher_lock_key

    def close(self) -> None:
        # The pool's lifetime counters are the cheapest saturation telemetry
        # there is; surfacing them at close costs one log line per process.
        try:
            _log.info("pool stats at close: %s", self.pool_stats())
        except Exception:  # pragma: no cover - telemetry must never block close
            pass
        self._pool.close()
        liveness = getattr(self, "_liveness_conn", None)
        if liveness is not None:
            liveness.close()  # dropping the session releases the lock

    @property
    def names(self) -> dict[str, str]:
        return dict(self._names)

    # -- per-connection setup ----------------------------------------

    def _configure(self, conn: psycopg.Connection[Any]) -> None:
        conn.cursor_factory = _RecordingCursor
        conn.execute(self._set_search_path())
        # Session guards, once per physical connection rather than per
        # checkout. Both are expressed in milliseconds and both take 0 as
        # "no limit", which is what a 0 setting means here too.
        for guc, seconds in (
            (
                "idle_in_transaction_session_timeout",
                self._idle_in_transaction_timeout_s,
            ),
            ("statement_timeout", self._statement_timeout_s),
        ):
            conn.execute(
                sql.SQL("SET {} TO {}").format(
                    sql.Identifier(guc), sql.Literal(f"{int(seconds) * 1000}ms")
                )
            )
        for oid in self._enum_oids:
            # Every status port is typed `Literal[...]`, i.e. `str`. Text-format
            # reads give that for free, but psycopg has no BINARY loader for an
            # OID it has never seen and returns `bytes` instead of raising — a
            # silently wrong type on the fast path. Registering both formats is
            # the obligation the schema records.
            conn.adapters.register_loader(oid, TextLoader)
            conn.adapters.register_loader(oid, TextBinaryLoader)
        # The pool requires `configure` to hand back an IDLE connection, and
        # psycopg opens a transaction on the first execute. Without this the pool
        # discards every connection it builds and open() times out.
        conn.commit()

    def _set_search_path(self) -> sql.Composed:
        """This deployment's schemas, then PostGIS's.

        Every repository writes UNQUALIFIED table names and relies on this, the
        way the DuckDB adapter relies on being attached to one file. The three
        sub-schemas carry the deployment prefix (`<name>_curated` and friends),
        so `curated.feature` would not resolve even though that is what the
        migration and every architecture document call it. What makes the
        reliance safe is that no table name occurs in more than one of the four
        schemas — asserted, not assumed, by
        tests/integration/test_postgres_project_schema.py.

        Order matters: the deployment's schemas come first so an unqualified name
        resolves to this tenant's table, and the extension's schema comes last so
        `geometry` and its operators are visible without qualifying every use.
        """
        return sql.SQL("SET search_path TO {}").format(
            sql.SQL(", ").join(
                sql.Identifier(n)
                for n in (
                    self._names["global"],
                    self._names["catalog"],
                    self._names["curated"],
                    self._names["serving"],
                    self._extension_schema,
                )
            )
        )

    def _load_enum_oids(self, conn: psycopg.Connection[Any]) -> None:
        """Discover this deployment's enum OIDs, BEFORE the pool opens.

        Ordering is the whole mechanism: `_configure` registers the text
        loaders for these OIDs on each new physical connection, so the OIDs
        must be known before the first pooled connection exists. (An earlier
        version discovered them after bootstrap-through-the-pool and called
        `pool.check()` to "refresh" — but check() only replaces broken
        connections; healthy ones kept their loader-less adapter map and
        binary cursors read enum columns as bytes.)
        """
        rows = conn.execute(
            "SELECT oid FROM pg_type WHERE typtype = 'e' AND typnamespace = "
            "to_regnamespace(%s)",
            (self._names["global"],),
        ).fetchall()
        self._enum_oids = tuple(int(r[0]) for r in rows)

    # -- schema bootstrap --------------------------------------------

    def _check_runtime_role(self, conn: psycopg.Connection[Any]) -> None:
        """Refuse privileged substitutes and accidental maintenance API logins."""
        if self._runtime_role is None:
            return
        row = conn.execute(
            "SELECT rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole "
            "OR has_database_privilege(current_database(),'CREATE') "
            "OR EXISTS(SELECT 1 FROM pg_database WHERE datname=current_database() "
            "AND pg_has_role(current_user,datdba,'MEMBER')) OR EXISTS ("
            "SELECT 1 FROM pg_roles elevated WHERE pg_has_role(current_user,elevated.oid,'MEMBER') "
            "AND (elevated.rolsuper OR elevated.rolbypassrls OR elevated.rolcreatedb OR elevated.rolcreaterole "
            "OR elevated.rolname IN ('pg_read_server_files','pg_write_server_files','pg_execute_server_program',"
            "'pg_read_all_data','pg_write_all_data','pg_signal_backend','pg_checkpoint','pg_maintain',"
            "'pg_monitor','pg_read_all_stats','pg_read_all_settings','pg_stat_scan_tables','pg_create_subscription'))), "
            "pg_has_role(current_user, %s, 'MEMBER'), "
            "pg_has_role(current_user, 'ghsci_maintenance', 'MEMBER'), "
            "EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname=ANY(%s) AND c.relkind IN ('r','p') "
            "AND (pg_has_role(current_user,c.relowner,'MEMBER') "
            "OR (c.relispartition AND has_table_privilege(c.oid,'SELECT,INSERT,UPDATE,DELETE')) "
            "OR (c.relname='_migration' AND has_table_privilege(c.oid,'INSERT,UPDATE,DELETE')))), "
            "EXISTS(SELECT 1 FROM pg_namespace WHERE nspname=ANY(%s) "
            "AND has_schema_privilege(oid,'CREATE')) "
            "FROM pg_roles WHERE rolname=current_user",
            (
                self._runtime_role,
                list(self._names.values()),
                list(self._names.values()),
            ),
        ).fetchone()
        if row is None:
            raise MigrationError("PostgreSQL runtime login is unavailable")
        privileged, member, maintenance_member, protected_access, schema_create = row
        if (
            privileged
            or not member
            or protected_access
            or schema_create
            or (self._runtime_role == "ghsci_app" and maintenance_member)
        ):
            raise MigrationError(
                "PostgreSQL runtime login does not satisfy its restricted role"
            )

    def _verify_migrations(self, conn: psycopg.Connection[Any]) -> None:
        """Runtime startup is read-only, including on an empty/old deployment."""
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            try:
                recorded = dict(
                    conn.execute(
                        sql.SQL("SELECT name, checksum FROM {}._migration").format(
                            sql.Identifier(self._names["global"])
                        )
                    ).fetchall()
                )
            except psycopg.errors.UndefinedTable as exc:
                raise MigrationError(
                    "Database is not initialized; run the offline PostgreSQL migrator"
                ) from exc
            with resources.as_file(
                resources.files("ghsci_server.storage_postgres.migrations")
            ) as directory:
                migrations = discover_migrations(Path(directory))
            if [m.id for m in migrations] != list(_MIGRATIONS) or set(recorded) != set(
                _MIGRATIONS
            ):
                raise MigrationError(
                    "Database migration set differs from this release; run the offline migrator"
                )
            for migration in migrations:
                if recorded[migration.id] is None:
                    raise MigrationError(
                        "Migration ledger has unverified entries; run the offline migrator"
                    )
                if recorded[migration.id] != migration.checksum:
                    raise MigrationChecksumMismatch(
                        migration_id=migration.id,
                        applied_checksum=recorded[migration.id],
                        file_checksum=migration.checksum,
                    )

    def _bootstrap(self, conn: psycopg.Connection[Any]) -> None:
        """Create the schemas and apply the migrations, once — with the same
        checksum drift detection the DuckDB and SQLite runners enforce.

        Guarded by a `_migration` ledger in the same shape the DuckDB runner
        keeps, so a second process opening the same deployment does not reapply.
        The advisory lock makes concurrent first-opens safe: without it two
        workers starting together both see an empty ledger.

        Runs on the direct setup connection `open()` provides, BEFORE the pool
        opens — the migrations create the enum types whose OIDs every pooled
        connection's `configure` needs. One transaction: a crash mid-way
        leaves nothing applied and nothing recorded.

        Checksums hash the RAW template text (before ``@schema@`` rendering),
        so the recorded value is deployment-independent. Ledgers written
        before the checksum column existed are stamped in place — forward-only
        discipline makes "current file bytes = applied bytes" the correct
        assumption for that one upgrade — and every later boot verifies, so an
        edited applied migration refuses to open here exactly as it does on
        the embedded backends (``MigrationChecksumMismatch``).
        """
        with resources.as_file(
            resources.files("ghsci_server.storage_postgres.migrations")
        ) as migration_dir:
            migrations = discover_migrations(Path(migration_dir))
        # The explicit order tuple stays the adapter's contract (the schema
        # tests read it); a file dropped into the directory without updating
        # it must fail loudly, not silently apply in lexical order.
        if [m.id for m in migrations] != list(_MIGRATIONS):
            raise MigrationError(
                "migration directory does not match the adapter's declared "
                f"order: {[m.id for m in migrations]} vs {list(_MIGRATIONS)}"
            )
        with conn.transaction():
            conn.execute(
                sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                    sql.Identifier(self._names["global"])
                )
            )
            conn.execute(self._set_search_path())
            # A 64-bit key derived from the schema name: two deployments in one
            # database must not serialise against each other.
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (self._names["global"],),
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS _migration ("
                "  name TEXT PRIMARY KEY,"
                "  applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            # Retrofit for pre-checksum ledgers; a no-op afterwards. Inside
            # the advisory-locked transaction like everything else here.
            conn.execute(
                "ALTER TABLE _migration ADD COLUMN IF NOT EXISTS checksum TEXT"
            )
            applied: dict[str, str | None] = {
                r[0]: r[1]
                for r in conn.execute(
                    "SELECT name, checksum FROM _migration"
                ).fetchall()
            }
            for migration in migrations:
                if migration.id not in applied:
                    rendered = _skip_provisioned_role_creation(
                        conn, _render(migration.sql, self._names)
                    )
                    conn.execute(rendered.encode())
                    conn.execute(
                        "INSERT INTO _migration (name, checksum) VALUES (%s, %s)",
                        (migration.id, migration.checksum),
                    )
                    continue
                recorded = applied[migration.id]
                if recorded is None:
                    # The one pre-checksum upgrade: stamping IS the decision
                    # (there is no second value to verify against — see
                    # docstring).
                    conn.execute(
                        "UPDATE _migration SET checksum = %s "
                        "WHERE name = %s AND checksum IS NULL",
                        (migration.checksum, migration.id),
                    )
                elif recorded != migration.checksum:
                    raise MigrationChecksumMismatch(
                        migration_id=migration.id,
                        applied_checksum=recorded,
                        file_checksum=migration.checksum,
                    )

    def analyze(self, tables: tuple[str, ...]) -> None:
        """Refresh planner statistics on ``tables``, right after a bulk write.

        A bulk apply leaves the planner with pre-load statistics until
        autovacuum's next pass (up to ``autovacuum_naptime``, one minute by
        default) — and the reads that follow a load run exactly inside that
        window. Measured on the first tile read after a 200k-feature load:
        23.8 s on stale statistics, 11 ms after ANALYZE, which itself costs
        ~170 ms and samples a bounded number of rows regardless of table size.

        Skipped inside a unit of work, deliberately: ANALYZE takes
        ShareUpdateExclusiveLock, and holding that for the remainder of an
        enclosing transaction would serialise against every other writer
        sharing these deployment-wide tables. The outermost apply owns the
        transaction and runs this after its commit.
        """
        if self._active.get() is not None:
            return
        with self._checked_out() as conn:
            conn.execute(
                sql.SQL("ANALYZE {}").format(
                    sql.SQL(", ").join(sql.Identifier(t) for t in tables)
                )
            )

    def drop(self) -> None:
        """Remove every schema this deployment owns. Test teardown only.

        On the privileged DSN, not the pool: DROP SCHEMA needs ownership,
        which the runtime role deliberately lacks under `app_dsn`.

        One schema per transaction, and one drop at a time on the database. A
        transaction holds a lock for every object it drops, so the four schemas of
        each of sixteen xdist workers at once overran the lock table ("out of
        shared memory"), and a teardown that failed left its schemas behind.
        """
        with psycopg.connect(self._dsn, autocommit=True) as conn:
            # Session-level, so closing the connection releases it.
            conn.execute("SELECT pg_advisory_lock(%s)", (_DROP_LOCK,))
            for key in ("serving", "curated", "catalog", "global"):
                conn.execute(
                    sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                        sql.Identifier(self._names[key])
                    )
                )

    # -- use ---------------------------------------------------------
    #
    # The reentrancy rule for everything below: a PRIVATE helper takes the
    # caller's `conn`; only public methods may check one out. A helper that
    # borrows a second pooled connection while its caller holds one deadlocks
    # a (perfectly valid) max_size=1 pool and reads a different snapshot.
    # `unit_of_work` is the sanctioned exception — `connection()` inside one
    # reuses the claimed connection via the context variable.

    @property
    def in_unit_of_work(self) -> bool:
        """Whether this context is inside an open unit of work."""
        return self._active.get() is not None

    @contextmanager
    def _checked_out(self) -> Iterator[psycopg.Connection[Any]]:
        """A pooled checkout with the WAIT measured.

        Queueing for a free connection is where saturation shows first, and
        the recorder used to report it as zero by construction. The wait is
        attributed via ``record_db_wait`` — time, not a phantom statement.
        """
        recorder = current_task_performance()
        started = time.perf_counter()
        with self._pool.connection() as conn:
            if recorder is not None:
                recorder.record_db_wait(time.perf_counter() - started)
            with self._in_use_lock:
                self._in_use.add(conn)
            try:
                yield conn
            finally:
                with self._in_use_lock:
                    self._in_use.discard(conn)

    def cancel_running(self) -> int:
        """Ask the server to cancel the statement on every checked-out
        connection; returns how many were asked. Callable from any thread.

        A run's cancel flag is polled between tasks, so without this a cancel
        waits for the running statement however long it takes — a London
        re-run sat in `cancelling` behind one for over an hour. The
        interrupted statement raises `QueryCanceled` in its own thread.
        """
        with self._in_use_lock:
            conns = list(self._in_use)
        for conn in conns:
            try:
                conn.cancel_safe(timeout=5.0)
            except Exception:  # noqa: BLE001 - best effort, per connection
                _log.warning("could not cancel a running statement", exc_info=True)
        return len(conns)

    @property
    def tile_statement_timeout_ms(self) -> int:
        """The per-transaction ceiling on one map-tile read, in milliseconds;
        ``0`` is off. Rounded up, so a sub-millisecond setting still bounds."""
        seconds = self._tile_statement_timeout_s
        return max(1, round(seconds * 1000)) if seconds > 0 else 0

    def pool_stats(self) -> dict[str, Any]:
        """psycopg_pool's counters (requests, waits, usage) plus this
        adapter's effective connection ceiling — ``max_size`` pooled plus the
        dedicated liveness session."""
        stats = dict(self._pool.get_stats())
        stats["ceiling"] = int(stats.get("pool_max", 0)) + 1
        return stats

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[Any]]:
        """A connection to run one statement on.

        Inside a unit of work this is the connection that unit claimed, handed
        out without committing or returning it to the pool — the enclosing block
        owns both. Outside one it is a pooled connection with the acting
        principal bound for the session.

        `SET LOCAL` needs a transaction, and psycopg opens one lazily on first
        execute, so the RLS principal is bound inside an explicit transaction
        block and cannot survive pool return. An absent principal grants no
        project access to a restricted login; maintenance uses its own role.
        """
        active = self._active.get()
        if active is not None:
            yield active
            return
        with self._checked_out() as conn:
            principal = current_principal()
            if principal is None:
                yield conn
                return
            with conn.transaction():
                conn.execute(
                    "SELECT set_config('ghsci.principal', %s, true)", (principal,)
                )
                yield conn

    @contextmanager
    def unit_of_work(self) -> Iterator[None]:
        """Make every repository call in this block one transaction.

        Reentrant, and that is free rather than emulated: a nested
        `conn.transaction()` in psycopg is a SAVEPOINT, so an inner block can
        roll back to where it started without discarding the outer one. The
        DuckDB primitive has to count nesting depth per thread per connection and
        issue BEGIN/COMMIT exactly once on the outermost, because it holds a
        process-wide reentrant lock and DuckDB has no savepoints to lean on.
        """
        active = self._active.get()
        if active is not None:
            with active.transaction():
                yield
            return
        with self._checked_out() as conn:
            principal = current_principal()
            token = self._active.set(conn)
            try:
                with conn.transaction():
                    if principal is not None:
                        conn.execute(
                            "SELECT set_config('ghsci.principal', %s, true)",
                            (principal,),
                        )
                    yield
            finally:
                self._active.reset(token)
