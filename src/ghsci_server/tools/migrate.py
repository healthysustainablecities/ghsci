"""Offline PostgreSQL migration. Supply its credential only to this process.

Example: python -m ghsci_server.tools.migrate --dsn-env GHSCI_MIGRATION_DSN
The runtime does not need or inherit that environment variable.
"""

import argparse
import os

import psycopg

from ghsci_server.storage_postgres import PostgresBackend
from ghsci_server.storage_postgres._connection import validate_schema_name


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn-env", default="GHSCI_MIGRATION_DSN")
    parser.add_argument("--schema", default="ghsci")
    args = parser.parse_args()
    try:
        validate_schema_name(args.schema)
    except ValueError as exc:
        parser.error(str(exc))
    dsn = os.environ.get(args.dsn_env)
    if not dsn:
        parser.error(f"environment variable {args.dsn_env} is not set")
    try:
        backend = PostgresBackend(dsn=dsn, schema=args.schema, min_size=1, max_size=1)
        backend.close()
    except psycopg.Error:
        # Driver errors can contain credential-bearing connection options.
        parser.exit(
            1,
            "PostgreSQL migration failed; check database permissions and server diagnostics\n",
        )


if __name__ == "__main__":
    main()
