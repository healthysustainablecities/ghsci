# scripts/migrate.py
import argparse
import logging
from pathlib import Path
import re
import sys
from typing import List, Optional, Set

from ghsci.settings import config, core_config
from ghsci.spatial.db.connection import DuckDBConnection

class MigrationError(Exception):
    """Custom exception for migration errors."""
    pass

class MigrationEngine:
    """
    Handles discovery, validation, and application of database migrations for DuckDB.
    Uses a singleton connection for safe write access and tracks applied migrations.
    """
    MIGRATION_FILENAME_PATTERN = re.compile(r"^\d{4}_.+\.sql$")

    def __init__(self, migrations_path: Path, conn=None, logger: Optional[logging.Logger] = None):
        """
        Initialize the MigrationEngine.
        Args:
            migrations_path (Path): Path to the directory containing migration SQL files.
            conn: Optional DuckDB connection (for testability).
            logger: Optional logger instance.
        """
        self.migrations_path = migrations_path
        self.conn = conn if conn is not None else DuckDBConnection().conn
        self.logger = logger or logging.getLogger(__name__)

    def get_applied_migrations(self) -> Set[str]:
        """
        Fetch the set of applied migration filenames from the schema_migrations table.
        Returns:
            Set[str]: Set of applied migration filenames.
        """
        try:
            rows = self.conn.execute("SELECT version FROM schema_migrations").fetchall()
            return set(row[0] for row in rows)
        except Exception as e:
            self.logger.error(f"Could not fetch applied migrations: {e}")
            return set()

    @staticmethod
    def discover_migrations(migrations_path: Path) -> List[Path]:
        """
        Discover and return a sorted list of migration SQL files in the given directory.
        Args:
            migrations_path (Path): Path to the directory containing migration SQL files.
        Returns:
            List[Path]: Sorted list of migration SQL file paths.
        """
        return sorted(f for f in migrations_path.iterdir() if f.suffix == '.sql')

    def validate_migrations(self, migration_files: List[Path]) -> None:
        """
        Validate migration files for duplicates and naming convention.
        Raises:
            MigrationError: If duplicates or invalid names are found.
        """
        seen = set()
        for f in migration_files:
            if f.name in seen:
                raise MigrationError(f"Duplicate migration filename found: {f.name}")
            seen.add(f.name)
            if not self.MIGRATION_FILENAME_PATTERN.match(f.name):
                raise MigrationError(f"Migration filename does not match pattern NNNN_description.sql: {f.name}")

    def migration_status(self) -> None:
        """
        Print the status of applied and pending migrations.
        """
        applied = self.get_applied_migrations()
        all_migs = [f.name for f in self.discover_migrations(self.migrations_path)]
        pending = [m for m in all_migs if m not in applied]
        self.logger.info("Applied migrations:")
        for mig in sorted(applied):
            self.logger.info(f"  {mig}")
        if pending:
            self.logger.info("Pending migrations:")
            for mig in pending:
                self.logger.info(f"  {mig}")
        else:
            self.logger.info("No pending migrations.")

    def dry_run(self) -> None:
        """
        Print the migrations that would be applied (but do not apply them).
        """
        applied = self.get_applied_migrations()
        pending = [sql_file.name for sql_file in self.discover_migrations(self.migrations_path) if sql_file.name not in applied]
        if pending:
            self.logger.info("Migrations to be applied:")
            for name in pending:
                self.logger.info(f"  {name}")
        else:
            self.logger.info("No migrations to be applied.")

    def apply_migration_transaction(self, sql_file: Path) -> None:
        """
        Apply a single migration file within a transaction.
        Args:
            sql_file (Path): Path to the migration SQL file to apply.
        Raises:
            Exception: If the migration fails, the exception is raised after rollback.
        """
        with open(sql_file, 'r') as f:
            sql = f.read()
            try:
                self.conn.execute("BEGIN TRANSACTION;")
                self.conn.execute(sql)
                self.conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (?)", [sql_file.name]
                )
                self.conn.execute("COMMIT;")
                self.logger.info(f"Applied migration: {sql_file.name}")
            except Exception as e:
                self.conn.execute("ROLLBACK;")
                self.logger.error(f"Failed to apply migration: {sql_file.name}: {e}")
                raise

    def apply_migrations(self, continue_on_error: bool = False) -> None:
        """
        Apply all unapplied migrations in order. Skips already applied migrations.
        Stops on first failure unless continue_on_error is True.
        Args:
            continue_on_error (bool): If True, continue applying migrations after a failure.
        """
        applied = self.get_applied_migrations()
        migration_files = self.discover_migrations(self.migrations_path)
        try:
            self.validate_migrations(migration_files)
        except MigrationError as e:
            self.logger.error(f"Migration validation error: {e}")
            raise
        for sql_file in migration_files:
            if sql_file.name in applied:
                self.logger.warning(f"Skipped (already applied): {sql_file.name}")
                continue
            self.logger.info(f"Applying migration: {sql_file.name}")
            try:
                self.apply_migration_transaction(sql_file)
            except Exception:
                if not continue_on_error:
                    break
        self.logger.info("All migrations complete.")

def main():
    parser = argparse.ArgumentParser(description="Manage DuckDB migrations.")
    parser.add_argument("--status", action="store_true", help="Show migration status and exit.")
    parser.add_argument("--dry-run", action="store_true", help="Show migrations that would be applied.")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    engine = MigrationEngine(core_config.migrations_dir)

    try:
        if args.status:
            engine.migration_status()
        elif args.dry_run:
            engine.dry_run()
        else:
            engine.apply_migrations()
    except Exception as e:
        logging.error(f"Migration failed: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()