"""Per-project partition lifecycle for the curated fact tables.

Migration 0011 turned the five large curated tables into LIST partitions keyed
on ``project_id``. That buys two things, and both depend on a partition
existing for each project:

* project deletion becomes a catalog operation — ``DROP TABLE`` per partition
  instead of the 78.5 s row-by-row cascade measured on the deployment;
* every index is scoped to one city rather than the whole estate, so index size
  stops growing with the number of projects.

The DEFAULT partition is a correctness net, not a destination. Rows for a
project with no partition land there and work perfectly — but once they do, that
project can never be given a partition, because PostgreSQL must prove no default
row belongs in the new one and refuses when some does. So partitions are created
with the project, before any curated row can exist, and this module is the only
place that knows their names.
"""

from __future__ import annotations

from typing import Any

from psycopg import sql

from ghsci.storage.ids import ProjectId

#: Child-first, the same order the row deletes use and for the same reason: a
#: partition of `feature` cannot go while `observation` rows still reference the
#: features in it.
PARTITIONED_TABLES: tuple[str, ...] = (
    "indicator_result",
    "grid_cell_block",
    "grid_block",
    "observation_lineage",
    "observation",
    "feature_relationship",
    "feature",
)


def _suffix(project_id: ProjectId) -> str:
    """Partition-name suffix for a project.

    Dashes are stripped because a partition name is an identifier and
    ``feature_p<uuid>`` with dashes would need quoting at every call site.
    Migration 0011 builds the same name for pre-existing projects; the two must
    agree, so this is the only definition of the rule.
    """
    return str(project_id).replace("-", "")


def partition_name(table: str, project_id: ProjectId) -> str:
    return f"{table}_p{_suffix(project_id)}"


def _parent_schema(conn: Any) -> str:
    """The schema the partitioned parents actually live in.

    Read from the catalog rather than assumed, because the two halves of an
    unqualified ``CREATE TABLE ... PARTITION OF`` do NOT resolve alike: the
    parent is looked up along ``search_path`` (finding the curated schema),
    while the new partition is created in the FIRST schema on that path — the
    global one. The result attaches to the right parent and routes rows
    correctly, so nothing fails, but the partitions end up in a different
    schema from the ones migration 0011 created in curated. That split is
    invisible until something enumerates the curated schema — a per-schema
    dump, a grant loop, an index audit — and quietly misses them.

    One query for all five: they are parents of the same migration and always
    share a schema.
    """
    row = conn.execute(
        "SELECT n.nspname FROM pg_class c JOIN pg_namespace n "
        "ON n.oid = c.relnamespace WHERE c.oid = %s::regclass",
        (PARTITIONED_TABLES[0],),
    ).fetchone()
    if row is None:  # pragma: no cover - the parent is created by 0011
        raise RuntimeError(
            f"partitioned parent {PARTITIONED_TABLES[0]!r} not found on search_path"
        )
    return str(row[0])


def create_project_partitions(conn: Any, project_id: ProjectId) -> None:
    """Give one project its partition of every curated fact table.

    Idempotent: a project created twice (a retried request, a re-seeded
    example) must not fail here, and ``IF NOT EXISTS`` is cheaper than asking
    the catalog first.
    """
    schema = _parent_schema(conn)
    for table in PARTITIONED_TABLES:
        partition = sql.Identifier(schema, partition_name(table, project_id))
        conn.execute(
            sql.SQL(
                "CREATE TABLE IF NOT EXISTS {partition} "
                "PARTITION OF {parent} FOR VALUES IN ({project})"
            ).format(
                partition=partition,
                parent=sql.Identifier(schema, table),
                project=sql.Literal(str(project_id)),
            )
        )
        # Autovacuum thresholds belong on the PARTITION: reloptions are
        # per-relation and a partition inherits none from its parent, so
        # anything set on the parent in a migration would apply to nothing that
        # holds rows. The defaults vacuum at 20% dead, which suits a table
        # updated continuously; an apply rewrites a project's rows in bulk and
        # the data is then read, so a fifth of the partition would sit dead —
        # and stay dead — until the next large write. 2% / 5% keeps the
        # visibility map and the planner's statistics current for the read
        # traffic that follows an apply, which is nearly all of it.
        conn.execute(
            sql.SQL(
                "ALTER TABLE {partition} SET ("
                "autovacuum_vacuum_scale_factor = 0.02, "
                "autovacuum_analyze_scale_factor = 0.05)"
            ).format(partition=partition)
        )


def analyze_project_partition(conn: Any, project_id: ProjectId, table: str) -> None:
    """Refresh one project's partition statistics INSIDE the writing transaction.

    Every observation, lineage, relationship and indicator row runs a foreign-key
    check against ``feature`` or ``observation``, and the session caches that
    check's plan. Planned while this project's partition was empty, the plan is
    a scan of the partition — and nothing tells the session otherwise, because
    ANALYZE of an empty partition leaves pg_class unchanged and so invalidates
    nothing. The bulk insert then pays one scan of the whole partition PER ROW:
    measured on the deployment, 183k grid cells persisted in 2802 s, quadratic
    in the batch; 0.7 s for 60k rows once the partition is analyzed right after
    its insert (the check replans against a populated relation).

    Scoped to the project's own partition, so the ShareUpdateExclusiveLock it
    holds until commit serialises nothing another tenant does — that lock on
    the deployment-wide parents is why ``PostgresConnections.analyze`` refuses
    to run inside a unit of work. A project predating migration 0011 has no
    partition; its rows live in the default one, which the post-commit ANALYZE
    of the parents covers.
    """
    if table not in PARTITIONED_TABLES:
        raise ValueError(f"unsupported statistics target: {table}")
    if conn.execute("SELECT row_security_active(%s::regclass)", (table,)).fetchone()[0]:
        # The restricted runtime role cannot ANALYZE directly. The definer
        # validates tenant authorization and targets just this partition.
        # Its fixed search path and non-public EXECUTE grant are migration-owned.
        conn.execute("SELECT refresh_project_statistics(%s, %s)", (project_id, table))
        return
    schema = _parent_schema(conn)
    name = partition_name(table, project_id)
    exists = conn.execute("SELECT to_regclass(%s)", (f"{schema}.{name}",)).fetchone()
    if exists is None or exists[0] is None:
        return
    conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(schema, name)))


def drop_all_project_partitions(conn: Any) -> None:
    """Every project partition of every curated fact table, read from the catalog.

    For the factory reset, which must reach partitions whose ``projects`` row is
    already gone — the shape a deployment is left in when a reset purges
    PostgreSQL and then fails on the control plane. Child-first across the
    tables for the reason ``drop_project_partitions`` gives; the DEFAULT
    partitions stay, and the TRUNCATE that follows empties them.
    """
    schema = _parent_schema(conn)
    for table in PARTITIONED_TABLES:
        partitions = [
            row[0]
            for row in conn.execute(
                "SELECT c.relname FROM pg_inherits i "
                "JOIN pg_class c ON c.oid = i.inhrelid "
                "WHERE i.inhparent = %s::regclass "
                "AND pg_get_expr(c.relpartbound, c.oid) <> 'DEFAULT' "
                "ORDER BY c.relname",
                (f"{schema}.{table}",),
            ).fetchall()
        ]
        for partition in partitions:
            conn.execute(
                sql.SQL("ALTER TABLE {} DETACH PARTITION {}").format(
                    sql.Identifier(schema, table), sql.Identifier(schema, partition)
                )
            )
            conn.execute(
                sql.SQL("DROP TABLE {}").format(sql.Identifier(schema, partition))
            )


def drop_project_partitions(conn: Any, project_id: ProjectId) -> None:
    """Remove one project's curated data as a catalog operation.

    ``IF EXISTS`` because a project whose rows predate 0011's partition set — or
    which never had one — is deleted by the ordinary row deletes that follow
    this call. Dropping nothing is then the correct outcome, not an error.
    """
    # Qualified for the same reason the create path is: an unqualified name
    # here resolves along ``search_path``, which reaches the curated schema
    # only after the global one — so the drop must name the schema its
    # partitions were actually created in.
    schema = _parent_schema(conn)
    for table in PARTITIONED_TABLES:
        partition = partition_name(table, project_id)
        # DETACH first, then DROP. A partition of a REFERENCED table cannot be
        # dropped while a foreign key on another partitioned table depends on
        # it — `observation_lineage -> observation` is exactly that — and
        # `DROP ... CASCADE` would take the constraint itself, disabling the
        # check for every other project. Detaching removes the dependency for
        # this partition alone; the rows that referenced it left with the
        # child partition dropped one step earlier, and no other project can
        # reference it because the key is composite on `project_id`.
        #
        # Plain DETACH, not CONCURRENTLY: this runs inside the deletion's unit
        # of work, and CONCURRENTLY cannot run in a transaction block.
        conn.execute(
            sql.SQL(
                "DO $$ BEGIN "
                "IF to_regclass({name}) IS NOT NULL THEN "
                "EXECUTE format('ALTER TABLE %I.%I DETACH PARTITION %I.%I', "
                "{schema_literal}, {parent_literal}, "
                "{schema_literal}, {partition_literal}); "
                "END IF; END $$"
            ).format(
                name=sql.Literal(f"{schema}.{partition}"),
                schema_literal=sql.Literal(schema),
                parent_literal=sql.Literal(table),
                partition_literal=sql.Literal(partition),
            )
        )
        conn.execute(
            sql.SQL("DROP TABLE IF EXISTS {partition}").format(
                partition=sql.Identifier(schema, partition)
            )
        )
