"""Read-only database inventory and least-privilege preflight.

Use --dsn-env to name an environment variable, not a credential on argv.
No bootstrap, migrations, dataset reads, configuration changes or query logs.
This is a preflight, not proof of tenant isolation or performance capacity.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from ghsci_server.storage_postgres._connection import schema_names

_SETTINGS = (
    "shared_buffers",
    "work_mem",
    "hash_mem_multiplier",
    "maintenance_work_mem",
    "effective_cache_size",
    "max_connections",
    "max_parallel_workers_per_gather",
    "temp_file_limit",
    "statement_timeout",
    "lock_timeout",
    "idle_in_transaction_session_timeout",
    "track_io_timing",
    "io_method",
)


def inspect_database(conn: Any, schema: str) -> dict[str, Any]:
    """Inspect only deployment-scoped catalogs, using the actual login role."""
    names = list(schema_names(schema).values())
    version = conn.execute(
        "SELECT current_setting('server_version') AS postgres, "
        "current_setting('server_version_num')::int AS postgres_number, "
        "current_setting('transaction_read_only') AS read_only, "
        "(SELECT extversion FROM pg_extension WHERE extname='postgis') AS postgis"
    ).fetchone()
    spatial = conn.execute(
        "SELECT extnamespace::regnamespace::text AS schema FROM pg_extension WHERE extname='postgis'"
    ).fetchone()
    if spatial:
        versions = conn.execute(
            sql.SQL(
                "SELECT {}.postgis_lib_version() AS postgis_library, "
                "{}.postgis_geos_version() AS geos, {}.postgis_proj_version() AS proj"
            ).format(*[sql.Identifier(spatial["schema"])] * 3)
        ).fetchone()
        # PROJ may include host paths and network configuration after the
        # version. Keep only the actual version token in shareable reports.
        version.update({k: str(v).split()[0] for k, v in versions.items()})
    role = conn.execute(
        "SELECT rolname AS name, rolsuper AS superuser, rolbypassrls AS bypass_rls, "
        "rolcreatedb AS create_database, rolcreaterole AS create_role "
        "FROM pg_roles WHERE rolname = current_user"
    ).fetchone()
    relations = conn.execute(
        "SELECT n.nspname AS schema, c.relname AS name, c.relkind AS kind, "
        "c.relispartition AS partition, c.relrowsecurity AS rls, "
        "pg_has_role(current_user, c.relowner, 'MEMBER') AS can_assume_owner, "
        "has_table_privilege(c.oid, 'SELECT,INSERT,UPDATE,DELETE') AS direct_dml "
        "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname=ANY(%s) AND c.relkind IN ('r','p') "
        "ORDER BY n.nspname,c.relname",
        (names,),
    ).fetchall()
    create_schemas = conn.execute(
        "SELECT nspname FROM pg_namespace WHERE nspname=ANY(%s) "
        "AND has_schema_privilege(oid,'CREATE') ORDER BY nspname",
        (names,),
    ).fetchall()
    settings = conn.execute(
        "SELECT name,setting,unit,source,pending_restart FROM pg_settings "
        "WHERE name=ANY(%s) ORDER BY name",
        (list(_SETTINGS),),
    ).fetchall()
    return {
        "report_schema": 1,
        "scope": "catalog_preflight_only",
        "version": dict(version),
        "role": dict(role),
        "relations": [dict(r) for r in relations],
        "schema_create": [r["nspname"] for r in create_schemas],
        "settings": [dict(r) for r in settings],
    }


def failures(
    report: dict[str, Any], *, restricted: bool, postgres_major: int | None
) -> list[str]:
    """Fail closed on missing inventory; never call this a readiness certificate."""
    errors = []
    version = report["version"]
    if version["read_only"] != "on":
        errors.append("diagnostic transaction is not read-only")
    if not version["postgis"]:
        errors.append("PostGIS is not installed")
    if (
        postgres_major is not None
        and version["postgres_number"] // 10000 != postgres_major
    ):
        errors.append(f"expected PostgreSQL major {postgres_major}")
    if not report["relations"]:
        errors.append("deployment schema has no tables; check schema and permissions")
    if restricted:
        role = report["role"]
        if any(
            role[k]
            for k in ("superuser", "bypass_rls", "create_database", "create_role")
        ):
            errors.append("runtime login has administrative privileges")
        if report["schema_create"]:
            errors.append("runtime login can create schema objects")
        if any(r["can_assume_owner"] for r in report["relations"]):
            errors.append(
                "runtime login owns or can assume ownership of deployment tables"
            )
        if any(r["partition"] and r["direct_dml"] for r in report["relations"]):
            errors.append("runtime login has direct partition DML access")
        if any(r["kind"] == "p" and not r["rls"] for r in report["relations"]):
            errors.append("a partitioned parent is missing RLS")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn-env", default="GHSCI_TEST_POSTGRES_DSN")
    parser.add_argument("--schema", default="ghsci")
    parser.add_argument("--require-restricted", action="store_true")
    parser.add_argument("--require-postgres-major", type=int)
    args = parser.parse_args()
    # Validate before connecting; schema and DSN are never interpolated SQL.
    try:
        schema_names(args.schema)
    except ValueError as exc:
        parser.error(str(exc))
    dsn = os.environ.get(args.dsn_env)
    if not dsn:
        parser.error(f"environment variable {args.dsn_env} is not set")
    try:
        with psycopg.connect(
            dsn,
            connect_timeout=5,
            row_factory=dict_row,
            options="-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000",
        ) as conn:
            report = inspect_database(conn, args.schema)
    except psycopg.Error:
        # Driver messages may include connection strings or secret server
        # options. Operators get a safe failure, never a credential in stdout.
        sys.stdout.write(
            json.dumps({"errors": ["database preflight could not complete"]}) + "\n"
        )
        return 2
    report["errors"] = failures(
        report,
        restricted=args.require_restricted,
        postgres_major=args.require_postgres_major,
    )
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
