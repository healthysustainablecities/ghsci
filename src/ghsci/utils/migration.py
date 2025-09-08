import logging
from pathlib import Path

import duckdb

logger = logging.getLogger(__name__)


def run_migrations(db_path: Path, migrations_dir: Path):
    """
    Apply all .sql files in migrations_dir to the DuckDB database at db_path.
    Track applied migrations in the schema_migrations table.
    """
    conn = duckdb.connect(str(db_path))
    try:
        # Ensure schema_migrations table exists
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version VARCHAR PRIMARY KEY,
                applied_at TIMESTAMP DEFAULT now()
            );
        """
        )
        # List all .sql files in order
        migration_files = sorted(Path(migrations_dir).glob("*.sql"))
        # Get applied migrations
        applied = set(
            row[0]
            for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
        )
        for file in migration_files:
            version = file.name
            if version in applied:
                logger.info(f"Migration {version} already applied.")
                continue
            sql = file.read_text()
            logger.info(f"Applying migration {version}...")
            conn.execute(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version) VALUES (?)", [version]
            )
            logger.info(f"Migration {version} applied.")
    finally:
        conn.close()
