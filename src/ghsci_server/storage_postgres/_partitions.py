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


def create_project_partitions(conn: Any, project_id: ProjectId) -> None:
    """Give one project its partition of every curated fact table.

    Idempotent: a project created twice (a retried request, a re-seeded
    example) must not fail here, and ``IF NOT EXISTS`` is cheaper than asking
    the catalog first.
    """
    for table in PARTITIONED_TABLES:
        conn.execute(
            sql.SQL(
                "CREATE TABLE IF NOT EXISTS {partition} "
                "PARTITION OF {parent} FOR VALUES IN ({project})"
            ).format(
                partition=sql.Identifier(partition_name(table, project_id)),
                parent=sql.Identifier(table),
                project=sql.Literal(str(project_id)),
            )
        )


def drop_project_partitions(conn: Any, project_id: ProjectId) -> None:
    """Remove one project's curated data as a catalog operation.

    ``IF EXISTS`` because a project whose rows predate 0011's partition set — or
    which never had one — is deleted by the ordinary row deletes that follow
    this call. Dropping nothing is then the correct outcome, not an error.
    """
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
                "EXECUTE format('ALTER TABLE %I DETACH PARTITION %I', "
                "{parent_literal}, {partition_literal}); "
                "END IF; END $$"
            ).format(
                name=sql.Literal(partition),
                parent_literal=sql.Literal(table),
                partition_literal=sql.Literal(partition),
            )
        )
        conn.execute(
            sql.SQL("DROP TABLE IF EXISTS {partition}").format(
                partition=sql.Identifier(partition)
            )
        )
