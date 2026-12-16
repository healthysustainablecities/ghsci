"""Migrate projects from the DuckDB edition to a Postgres deployment.

An operator command, run once per switch, with the API **stopped**. The DSN is
the owner/maintenance role (it writes the project anchor and bypasses RLS),
never ``ghsci_app``:

    python -m ghsci_server.migrate --data-dir data \\
        --dsn postgresql://<owner>@db:5432/ghsci --all

It copies rows, not behaviour: every table the Postgres edition scopes by
``project_id`` with row ids preserved so every
foreign key survives. The values on the grid are files (ADR 0028): each one a row
names is checked, and copied when the server's data folder (``--target-data-dir``) is
another one; so are the satellite images the map shows. No other artifact moves: they
are made from the data, and both editions look for them under their ``data_dir``.

Why a table-level copy rather than replaying writes through the repositories:
the ports are the API's surface, and an API deliberately does not expose
everything a database holds. Retired feature/observation history, lineage
tokens and quarantine rows are exactly the things a port has
no reason to accept — and exactly the things a migration must not drop.
The repositories still get the last word twice over: the target schema is the
one the adapter bootstrapped (every constraint the ports rely on is enforced
on each copied row), and verification computes the **ports' own digests** on
both sides — the same digests the cross-backend parity suite trusts — so
"the copy is complete" is asserted by the code that will serve the data, not
by the code that copied it.

Differences between the editions, and how each is handled:

* **[D1] shape.** The DuckDB edition's project tables live in a per-project
  file and carry no ``project_id``; the Postgres edition keys one shared
  schema by it. Every such column is stamped with the project's id.
* **Geometry SRIDs.** DuckDB geometry carries none; the Postgres schema
  refuses SRID 0 (``CHECK (ST_SRID(geometry) <> 0)``). Each feature is
  stamped with its layer's CRS: EPSG:4326 for every layer except
  ``sample_point``, which lives in the network's metric CRS — read from the
  network sentinel, the same resolution the readers use.
* **Naive timestamps.** DuckDB's are UTC by convention; they are made
  explicit before Postgres sees them, not reinterpreted in a session zone.
* **Registry-synced tables** (``indicator_definition``
  and friends, ``report_definition``) are NOT copied: they are derived from
  code and the server syncs them itself at startup. ``project_layers_manifest``
  is not copied either — it is a cache the API rebuilds lazily, and copying it
  would only preserve staleness. Nor is the retired run/task/incident ledger,
  which nothing reads since run history moved to the control plane.

Safety contract: the copy reads the source through **read-only** connections. One
write may come first: a project file with a schema migration pending is upgraded in
place. Migration 0020 deletes its grid values, results and loader manifests, so keep
a copy of such a file if you may need the old version. The
target refuses a project that already exists
(re-running after a partial failure means deleting the target project first,
through the API's own deletion, not overwriting); and each project is one
transaction — there is no state in which half a project is visible. Its grid files are
in place before that transaction commits, and go if it does not.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple, cast
from uuid import UUID

import duckdb

from ghsci.orchestration.rasters import (
    composite_sources,
    publish_rasters,
    rasters_dir,
)
from ghsci.settings.deployment import DeploymentConfig
from ghsci.spatial._publish import durable_replace
from ghsci.spatial.grid_file import read_grid_file
from ghsci.spatial.snapshots import result_name
from ghsci.storage.duckdb.backend import (
    _PROJECT_MIGRATIONS,
    DuckdbBackend,
    _resolve_project_path,
)
from ghsci.storage.duckdb.feature import DuckdbFeatureRepository
from ghsci.storage.duckdb.migrations import (
    MigrationRunner,
    applied_migrations,
    discover_migrations,
    pending_migrations,
)
from ghsci.storage.duckdb.observation import DuckdbObservationRepository
from ghsci.storage.duckdb.scenario import DuckdbScenarioRepository
from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection
from ghsci.storage.ids import IndicatorResultSetId, ProjectId
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.project_config import ProjectRecord
from ghsci.storage.project_lifecycle import ProjectLifecycle
from ghsci_server.storage_postgres import PostgresBackend
from ghsci_server.storage_postgres.backend import _PROJECT_TABLES_CHILD_FIRST
from ghsci_server.storage_postgres.project_anchor import ensure_anchor

#: Copied per project, parents before children — the delete order reversed,
#: which is not a coincidence: both lists answer to the same foreign keys.
#: The derived tables the module docstring names are excluded on purpose.
#: ``project_config_snapshot`` is the control plane's now (it travels in
#: ``global.sqlite``, the same file in both editions), and the target's
#: ``projects`` anchor row is written by ``project_anchor.ensure``.
_SKIPPED = frozenset(
    {
        "project_layers_manifest",
        "project_config_snapshot",
    }
)
_COPY_ORDER: tuple[str, ...] = tuple(
    table for table in reversed(_PROJECT_TABLES_CHILD_FIRST) if table not in _SKIPPED
)

_PAGE_ROWS = 10_000


class MigrationError(RuntimeError):
    """A condition the operator must resolve; nothing was written."""


# ---------------------------------------------------------------------------
# source (DuckDB)
# ---------------------------------------------------------------------------


class _Layer(NamedTuple):
    """One grid layer: an input by its key, or the result set ``result_set``."""

    name: str
    result_set: UUID | None
    digest: str
    grid_digest: str


class _Source:
    """Read-only view over one project's two DuckDB databases."""

    def __init__(self, deployment: DeploymentConfig, project_id: ProjectId) -> None:
        self.project_id = project_id
        global_path = Path(deployment.storage.global_db_path)
        project_path = _resolve_project_path(deployment, project_id)
        if not global_path.is_file():
            raise MigrationError(f"no global database at {global_path}")
        if not project_path.is_file():
            raise MigrationError(
                f"project {project_id} has no database file at {project_path}"
            )
        # read_only is the safety contract, not an optimisation: whatever goes
        # wrong in the copy, the source cannot be what it went wrong to. It also
        # refuses to open while the API holds the file RW, which enforces the
        # "API stopped" precondition instead of documenting it.
        #
        # One amendment: a file the current release has not opened yet is upgraded
        # IN PLACE first. It is the migration pass every normal open performs, which a
        # read-only connection cannot, and both the copy and the digests assume a
        # migrated file. The migrations are not only schema: 0020 deletes the grid's
        # values, the results and the loader manifests, so the project asks for a run
        # afterwards. A file with nothing pending gets no write at all, which the
        # byte-identical test pins.
        self._upgrade_schema_if_stale(project_path)
        self._global = duckdb.connect(str(global_path), read_only=True)
        self._project = duckdb.connect(str(project_path), read_only=True)
        # Explicit rather than autoloaded: the feature read goes through
        # ST_AsWKB, and autoload silently depends on the extension already
        # being in the user's cache — an operator box that never ran the app
        # would fail mid-copy with an unrelated-looking error. INSTALL is a
        # no-op when cached and touches the extension directory, not the
        # read-only database.
        self._project.execute("INSTALL spatial; LOAD spatial;")
        # The digest ports want the repository surface, and the repositories
        # want the thread-safe wrapper every real caller hands them. Only the
        # two repositories carrying digests are built — the full project
        # backend cannot be, because one of its sibling repositories issues a
        # CREATE TABLE IF NOT EXISTS in its constructor, and this connection
        # is read-only as a matter of contract, not convenience.
        wrapped = cast("duckdb.DuckDBPyConnection", ThreadSafeConnection(self._project))
        scenarios = DuckdbScenarioRepository(wrapped)
        self.feature = DuckdbFeatureRepository(wrapped, scenarios)
        self.observation = DuckdbObservationRepository(wrapped, scenarios)

    @staticmethod
    def _upgrade_schema_if_stale(project_path: Path) -> None:
        migrations = discover_migrations(_PROJECT_MIGRATIONS)
        probe = duckdb.connect(str(project_path), read_only=True)
        try:
            pending = pending_migrations(migrations, applied_migrations(probe))
        finally:
            probe.close()
        if not pending:
            return
        print("  upgrading a project file of an earlier release in place")
        writer = duckdb.connect(str(project_path))
        try:
            MigrationRunner(writer).apply_migrations(migrations)
        finally:
            writer.close()

    def close(self) -> None:
        self._project.close()
        self._global.close()

    def qualified(self, table: str) -> tuple[Any, str]:
        """The connection holding ``table`` and its schema-qualified name.

        Resolved from each database's own catalog rather than a hand-kept
        map: the project file namespaces its tables (``catalog.``/
        ``curated.``), the global file does not, and a list here would be one
        more thing to drift.
        """
        for con in (self._project, self._global):
            row = con.execute(
                "SELECT table_schema FROM information_schema.tables "
                "WHERE table_name = ? AND table_schema NOT IN "
                "('information_schema', 'pg_catalog') LIMIT 1",
                [table],
            ).fetchone()
            if row is not None:
                return con, f"{row[0]}.{table}"
        raise MigrationError(f"table {table!r} exists in neither source database")

    def columns(self, table: str) -> list[str]:
        con, qualified = self.qualified(table)
        schema, name = qualified.split(".")
        rows = con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position",
            [schema, name],
        ).fetchall()
        return [str(r[0]) for r in rows]

    def rows(
        self, table: str, select: Sequence[str], where: str, params: list[Any]
    ) -> Iterator[list[tuple[Any, ...]]]:
        con, qualified = self.qualified(table)
        cursor = con.execute(
            f"SELECT {', '.join(select)} FROM {qualified} {where}",  # noqa: S608
            params,
        )
        while page := cursor.fetchmany(_PAGE_ROWS):
            yield page

    def grid_layers(self, known_slugs: list[str]) -> list[_Layer]:
        """Every grid layer a copied row names."""
        rows = self._project.execute(
            "SELECT attribute_key, NULL, digest, grid_digest, NULL "
            "FROM curated.grid_input UNION ALL "
            "SELECT indicator_slug, id, grid_layer_digest, grid_digest, network_mode "
            "FROM curated.indicator_result_set WHERE grid_layer_digest IS NOT NULL "
            "AND list_contains(?::VARCHAR[], indicator_slug) ORDER BY 1, 2",
            [known_slugs],
        ).fetchall()
        return [
            _Layer(
                name if result_set is None else result_name(name, mode),
                result_set,
                digest,
                grid,
            )
            for name, result_set, digest, grid, mode in rows
        ]

    def layer_srids(self) -> dict[str, int]:
        """``type_slug -> SRID`` for the feature copy.

        The same resolution ``storage/duckdb/_layer_crs.py`` performs:
        everything is EPSG:4326 except ``sample_point``, which is stored in
        the network's metric CRS, read from the network sentinel.
        """
        default = 4326
        row = self._project.execute(
            "SELECT attributes_json FROM curated.feature "
            "WHERE is_current = TRUE AND type_slug = 'network' LIMIT 1"
        ).fetchone()
        srids = {"sample_point": default}
        if row and row[0]:
            attrs = json.loads(row[0]) if isinstance(row[0], str) else row[0]
            crs = str(attrs.get("target_crs") or "")
            if crs.upper().startswith("EPSG:"):
                srids["sample_point"] = int(crs.split(":", 1)[1])
        return {"__default__": default, **srids}


# ---------------------------------------------------------------------------
# target (Postgres)
# ---------------------------------------------------------------------------


class _Target:
    def __init__(self, backend: PostgresBackend) -> None:
        self.backend = backend
        self._connections = backend._connections  # noqa: SLF001 - same edition
        self._column_types: dict[str, dict[str, str]] = {}

    def column_types(self, conn: Any, table: str) -> dict[str, str]:
        """``column -> udt_name`` for every column Postgres has on ``table``."""
        if table not in self._column_types:
            rows = conn.execute(
                "SELECT c.column_name, c.udt_name "
                "FROM information_schema.columns c "
                "WHERE c.table_name = %s "
                "AND c.table_schema = ANY(current_schemas(false))",
                (table,),
            ).fetchall()
            self._column_types[table] = {str(r[0]): str(r[1]) for r in rows}
        return self._column_types[table]


def _adapt(value: Any, udt: str) -> Any:
    """One source value made acceptable to one Postgres column."""
    if value is None:
        return None
    if udt == "jsonb":
        from psycopg.types.json import Jsonb

        return Jsonb(json.loads(value) if isinstance(value, str) else value)
    if udt == "timestamptz" and isinstance(value, datetime) and value.tzinfo is None:
        # DuckDB's convention is naive-UTC; saying so explicitly is what stops
        # the server's TimeZone setting from quietly shifting every row.
        return value.replace(tzinfo=UTC)
    return value


def _copy_table(
    source: _Source,
    target: _Target,
    conn: Any,
    table: str,
    project_id: ProjectId,
    srids: dict[str, int],
    known_slugs: list[str],
) -> int:
    pg_types = target.column_types(conn, table)
    if not pg_types:
        raise MigrationError(f"target has no table {table!r}")
    duck_columns = source.columns(table)
    shared = [c for c in duck_columns if c in pg_types]
    stamp_project = "project_id" in pg_types and "project_id" not in duck_columns
    is_feature = table == "feature"

    select = [f"ST_AsWKB({c})" if is_feature and c == "geometry" else c for c in shared]
    params: list[Any]
    if table == "indicator_result_set":
        where, params = (
            "WHERE project_id = ? AND list_contains(?::VARCHAR[], indicator_slug)"
            if "project_id" in duck_columns
            else "WHERE list_contains(?::VARCHAR[], indicator_slug)",
            (
                [str(project_id), known_slugs]
                if "project_id" in duck_columns
                else [known_slugs]
            ),
        )
    elif table == "indicator_result":
        # Follows its set's filter through the foreign key.
        where, params = (
            "WHERE result_set_id IN (SELECT id FROM curated.indicator_result_set "
            "WHERE list_contains(?::VARCHAR[], indicator_slug))",
            [known_slugs],
        )
    elif table == "indicator_result_generation_member":
        # The SAME retired-slug filter the set copy applies, for the same
        # reason: a member carries the slug as a foreign key onto
        # indicator_definition, and that table is registry-synced rather than
        # copied — so the target holds only the slugs today's code defines.
        # DuckDB keeps the retired definition row (sync upserts, it does not
        # delete), which is why the source can reference one at all.
        #
        # Without this, the copy inserts a member for a result set it
        # deliberately skipped two branches above and Postgres rejects the
        # batch. The generation tables were added to the copy list without
        # being added to the filter, so every project carrying a retired
        # result set failed to migrate — mid-window, after the API was stopped.
        where, params = (
            "WHERE list_contains(?::VARCHAR[], indicator_slug)",
            [known_slugs],
        )
    elif table == "file_asset":
        # The DuckDB repository appends a fresh row per registration, so a
        # rebuilt artifact accumulates history under one storage_uri; the
        # Postgres repository is idempotent per URI and its unique index says
        # so. Migrating the duplicates would trip that index, so the copy
        # keeps what Postgres itself would have kept: the most recent
        # registration of each URI.
        where, params = (
            "QUALIFY row_number() OVER (PARTITION BY storage_uri "
            "ORDER BY created_at DESC, id DESC) = 1",
            [],
        )
    elif "project_id" in duck_columns:
        where, params = "WHERE project_id = ?", [str(project_id)]
    else:
        where, params = "", []

    insert_columns = list(shared) + (["project_id"] if stamp_project else [])
    placeholders = ["%s"] * len(shared) + (["%s"] if stamp_project else [])
    if is_feature:
        geometry_at = shared.index("geometry")
        # The one column that cannot be a bare placeholder: the schema refuses
        # SRID 0, so the WKB is stamped with its layer's CRS as it lands.
        placeholders[geometry_at] = "ST_SetSRID(ST_GeomFromWKB(%s), %s)"
        type_slug_at = shared.index("type_slug")
    sql = (
        f"INSERT INTO {table} ({', '.join(insert_columns)}) "  # noqa: S608
        f"VALUES ({', '.join(placeholders)})"
    )

    total = 0
    with conn.cursor() as cursor:
        for page in source.rows(table, select, where, params):
            adapted = []
            for row in page:
                values: list[Any] = []
                for index, column in enumerate(shared):
                    value = _adapt(row[index], pg_types[column])
                    values.append(value)
                    if is_feature and index == geometry_at:
                        slug = str(row[type_slug_at])
                        values.append(srids.get(slug, srids["__default__"]))
                if stamp_project:
                    values.append(str(project_id))
                adapted.append(tuple(values))
            cursor.executemany(sql, adapted)
            total += len(adapted)
    return total


def _copy_layers(layers: list[_Layer], source: Path, target: Path) -> list[Path]:
    """Check the file of each layer against its digest, copied into ``target`` first
    unless that is ``source``; the files this added. Raises ``MigrationError``, and
    leaves none, when one is missing or damaged."""
    added: list[Path] = []
    same = source.resolve() == target.resolve()
    try:
        for layer in layers:
            file = source / f"{layer.digest}.tif"
            place = target / file.name
            if not file.is_file():
                raise _unreadable(layer, "missing")
            if not same and place not in added:
                added.append(place)
                _copy_file(file, place)
            try:
                read_grid_file(place, layer.grid_digest, layer.digest)
            except OSError as error:
                raise _unreadable(layer, "damaged") from error
    except BaseException:
        _remove_layers(added)
        raise
    return added


def _copy_file(file: Path, place: Path) -> None:
    place.parent.mkdir(parents=True, exist_ok=True)
    staged = place.with_name(f".{place.name}.tmp")
    try:
        shutil.copyfile(file, staged)
        durable_replace(staged, place)
    finally:
        staged.unlink(missing_ok=True)


def _publish_map(project: ProjectBackend, source: Path, target: Path) -> list[str]:
    """Make what the map of the moved project reads under ``target``, its artifact
    folder; the satellite layers whose image is gone. Their images are copied from
    ``source``, the folder of the original, or from the loaders' store."""
    lost: list[str] = []
    for slug, key, stored in composite_sources(project)[0]:
        place = rasters_dir(target) / f"{key}.tif"
        if place.is_file():
            continue
        image = rasters_dir(source) / place.name
        if not image.is_file():
            image = stored
        if image.is_file():
            _copy_file(image, place)
        else:
            lost.append(slug)
    publish_rasters(project, target)
    return lost


def _unreadable(layer: _Layer, problem: str) -> MigrationError:
    return MigrationError(
        f"the grid layer {layer.name!r}, grid/{layer.digest}.tif, is {problem}. Open "
        "the project in the desktop app, repair it in Settings, Maintenance, run it "
        "again, or clear its results there, and re-run this"
    )


def _remove_layers(files: list[Path]) -> None:
    for file in files:
        file.unlink(missing_ok=True)
    for folder in {file.parent for file in files}:
        if not any(folder.iterdir()):
            folder.rmdir()


# ---------------------------------------------------------------------------
# verification — the ports' own digests, both sides
# ---------------------------------------------------------------------------


def _verify(
    source: _Source, target: PostgresBackend, layers: list[_Layer]
) -> list[str]:
    """Value-level comparison through the repository ports.

    These are the digests the cross-backend parity suite already trusts:
    computed by each adapter's own SQL over its own store, so agreement means
    "the code that will serve this data sees exactly what the source served" —
    a materially stronger claim than matching row counts.
    """
    problems: list[str] = []
    pg = target.open_project_backend(source.project_id)
    duck = source

    slugs = [
        str(r[0])
        for r in source._project.execute(  # noqa: SLF001
            "SELECT DISTINCT type_slug FROM curated.feature ORDER BY 1"
        ).fetchall()
    ]
    for slug in slugs:
        mine = duck.feature.digest_current_features(feature_type_slug=slug)
        theirs = pg.feature.digest_current_features(feature_type_slug=slug)
        if mine != theirs:
            problems.append(f"feature digest mismatch for {slug!r}: {mine} != {theirs}")

    pairs = source._project.execute(  # noqa: SLF001
        "SELECT DISTINCT o.attribute_key, f.type_slug FROM curated.observation o "
        "JOIN curated.feature f ON f.id = o.feature_id ORDER BY 1, 2"
    ).fetchall()
    for attribute_key, slug in pairs:
        mine = duck.observation.digest_current_values(
            attribute_key=str(attribute_key),
            feature_type_slug=str(slug),
            include_nulls=True,
        )
        theirs = pg.observation.digest_current_values(
            attribute_key=str(attribute_key),
            feature_type_slug=str(slug),
            include_nulls=True,
        )
        if mine != theirs:
            problems.append(
                f"value digest mismatch for ({attribute_key!r}, {slug!r}): "
                f"{mine} != {theirs}"
            )

    for layer in layers:
        stored = (
            pg.grid_layers.digest(layer.name)
            if layer.result_set is None
            else pg.indicator_result.get_result_set(
                IndicatorResultSetId(layer.result_set)
            ).grid_layer_digest
        )
        if layer.digest != stored:
            problems.append(
                f"grid layer mismatch for {layer.name!r}: {layer.digest} != {stored}"
            )
    return problems


# ---------------------------------------------------------------------------
# per-project driver
# ---------------------------------------------------------------------------


@contextmanager
def _open_source(
    deployment: DeploymentConfig, project_id: ProjectId
) -> Iterator[_Source]:
    source = _Source(deployment, project_id)
    try:
        yield source
    finally:
        source.close()


def migrate_project(
    deployment: DeploymentConfig,
    target: PostgresBackend,
    project_id: ProjectId,
    *,
    report: Any = print,
) -> dict[str, int]:
    """Copy one project and verify it. Returns per-table row counts."""
    lifecycle = target.project_lifecycle
    if lifecycle is None:
        raise MigrationError("the target has no data folder for the grid's values")
    artifacts = lifecycle.artifacts_dir(project_id)
    wrapper = _Target(target)
    counts: dict[str, int] = {}
    # Before the source opens: the plane's one-time import needs the global
    # DuckDB file read-write, which a read-only open in this process forbids.
    record = _plane_projects(deployment).get(project_id)
    connections = target._connections  # noqa: SLF001 - same edition
    # The refusals come before the source opens, which may upgrade it.
    with connections.connection() as probe:
        exists = probe.execute(
            "SELECT 1 FROM projects WHERE id = %s", (str(project_id),)
        ).fetchone()
    if exists:
        raise MigrationError(
            f"project {project_id} already exists on the target. Refusing to "
            "overwrite: delete it there first (through the API's own project "
            "deletion) and re-run."
        )
    if record is None:
        raise MigrationError(
            f"project {project_id} is not in the control plane's projects "
            "(deleted, or created on another deployment?)"
        )
    with connections.connection() as probe:
        namesake = probe.execute(
            "SELECT id FROM projects "
            "WHERE codename = %s AND owner_id IS NOT DISTINCT FROM %s",
            (record.codename, record.owner_id),
        ).fetchone()
    if namesake:
        raise MigrationError(
            f"another project on the target, {namesake[0]}, has the short name "
            f"{record.codename!r} and the same owner. Rename or delete one of the "
            "two and re-run."
        )
    with _open_source(deployment, project_id) as source:
        srids = source.layer_srids()
        # The registry-synced tables are skipped by the copy because the app
        # syncs them itself — at STARTUP, which by definition has not happened
        # on a target being migrated into. indicator_result_set carries a real
        # foreign key onto indicator_definition, so the sync happens here
        # first, through the same repository call startup makes. Result sets
        # naming a slug today's code no longer defines cannot land (nothing
        # could serve them: /indicators reads the registry); they are skipped
        # with their per-feature rows, and counted out loud rather than
        # silently.
        import ghsci.indicators.builtins  # noqa: F401 - registers the catalog
        from ghsci.indicators.registry import indicator_registry

        manifest = indicator_registry.to_manifest()
        target.open_project_backend(project_id).indicator_catalog.sync(manifest)
        known = sorted({definition.slug for definition in manifest.definitions})
        retired_row = source._project.execute(  # noqa: SLF001
            "SELECT count(*) FROM curated.indicator_result_set "
            "WHERE NOT list_contains(?::VARCHAR[], indicator_slug)",
            [known],
        ).fetchone()
        retired = int(retired_row[0]) if retired_row else 0
        if retired:
            report(
                f"  skipping {retired} result set(s) whose indicator slug is "
                "no longer in the registry (nothing could serve them)"
            )
        layers = source.grid_layers(known)
        files = _copy_layers(
            layers,
            ProjectLifecycle(deployment).grid_dir(project_id),
            lifecycle.grid_dir(project_id),
        )
        try:
            with connections.unit_of_work(), connections.connection() as conn:
                # The anchor the data copy's foreign keys point at, written INSIDE
                # this transaction so a failed copy leaves nothing behind.
                ensure_anchor(conn, record)
                for table in _COPY_ORDER:
                    counts[table] = _copy_table(
                        source, wrapper, conn, table, project_id, srids, known
                    )
        except BaseException:
            _remove_layers(files)
            raise
        # Fresh statistics on EVERY copied table before the digests — the same
        # post-bulk-write duty the apply path carries, and the list must be the
        # copy list, not the "big three". The first cut analyzed only
        # feature/observation/indicator_result, and the planner, still
        # estimating one relationship row for a project that had 125k, ran the
        # reporting-scope recursion as a per-level join-filter over the whole
        # project's relationships: the values endpoint ran for minutes and the
        # UI showed an empty map. One ANALYZE took it to 1.2 s.
        connections.analyze(tuple(counts))
        problems = _verify(source, target, layers)
    if problems:
        raise MigrationError(
            "verification failed AFTER commit — the copy is complete but "
            "disagrees with the source; delete the target project and report "
            "this:\n  " + "\n  ".join(problems)
        )
    # A project that is up to date asks for no run, so what its map reads is made here.
    # The move stands without it, and a second one would be refused.
    try:
        lost = _publish_map(
            target.open_project_backend(project_id),
            ProjectLifecycle(deployment).artifacts_dir(project_id),
            artifacts,
        )
    except Exception as error:  # noqa: BLE001 - the project itself has moved
        report(f"  moved, but its map is not ready ({error}): run the project again")
    else:
        if lost:
            report(
                f"  moved without the satellite images of {', '.join(lost)}, which "
                "are not on this disk: run its data preparation again"
            )
    copied = sum(counts.values())
    report(
        f"  {copied} rows across {len(counts)} tables, {len(layers)} grid layers; "
        "digests match"
    )
    return counts


def _plane_projects(deployment: DeploymentConfig) -> dict[ProjectId, ProjectRecord]:
    """Every project in the source deployment's control plane, hidden ones too.

    Opened through the manager so the one-time import of the frozen global
    store runs if this deployment has not opened its plane since the cutover.
    Everything is released before returning: the DuckDB source files are then
    opened read-only by ``_Source`` in this same process.
    """
    from ghsci.storage.manager import StorageManager

    manager = StorageManager(deployment=deployment)
    try:
        records = manager.open_control_plane().project_config.list_projects(
            visible=False
        )
    finally:
        manager.close_control_plane()
        # Only if the plane's open needed it (the one-time import): opening
        # the global file just to close it could create it.
        opened = manager._global_backend  # noqa: SLF001
        if opened is not None:
            cast("DuckdbBackend", opened).close()
    return {record.id: record for record in records}


def _project_ids(deployment: DeploymentConfig) -> list[ProjectId]:
    """Every project the control plane knows, oldest first."""
    return list(reversed(_plane_projects(deployment)))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ghsci_server.migrate",
        description="Copy projects from the DuckDB edition into a Postgres "
        "deployment, then verify the copy with the repositories' own digests. "
        "Run with the API stopped.",
    )
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument(
        "--target-data-dir",
        type=Path,
        help="the server's data folder, when it is not --data-dir",
    )
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--schema", default="ghsci")
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        help="project id to migrate (repeatable); default: none",
    )
    parser.add_argument("--all", action="store_true", help="migrate every project")
    arguments = parser.parse_args(argv)
    if not arguments.project and not arguments.all:
        parser.error("nothing selected: pass --project <id> (repeatable) or --all")

    deployment = DeploymentConfig.model_validate(
        {"storage": {"data_dir": str(arguments.data_dir)}}
    )
    selected = (
        _project_ids(deployment)
        if arguments.all
        else [ProjectId(UUID(p)) for p in arguments.project]
    )
    print(f"{len(selected)} project(s) to migrate")

    target_dir = arguments.target_data_dir or arguments.data_dir
    target = PostgresBackend(
        dsn=arguments.dsn,
        schema=arguments.schema,
        deployment=DeploymentConfig.model_validate(
            {"storage": {"data_dir": str(target_dir)}}
        ),
    )
    failures = 0
    try:
        for project_id in selected:
            print(f"- {project_id}")
            try:
                migrate_project(deployment, target, project_id)
            except MigrationError as error:
                failures += 1
                print(f"  FAILED: {error}", file=sys.stderr)
    finally:
        target.close()
    if failures:
        print(f"{failures} project(s) failed; the rest are complete", file=sys.stderr)
        return 1
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
