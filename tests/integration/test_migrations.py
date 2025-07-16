import pytest
import duckdb
from pathlib import Path
import shutil
import tempfile
from ghsci.spatial.db.migrate import MigrationEngine, MigrationError

@pytest.fixture
def temp_migrations_dir(tmp_path):
    # Create a temp migrations directory with a sample migration
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    migration_file = mig_dir / "0001_create_table.sql"
    migration_file.write_text("""
        CREATE TABLE test_table (id INTEGER PRIMARY KEY, name TEXT);
    """)
    return mig_dir

@pytest.fixture
def temp_duckdb(tmp_path):
    db_url = tmp_path / "test.duckdb"
    conn = duckdb.connect(str(db_url))
    # Create schema_migrations table
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY);")
    yield conn
    conn.close()


def test_apply_migrations(temp_migrations_dir, temp_duckdb):
    engine = MigrationEngine(temp_migrations_dir, conn=temp_duckdb)
    engine.apply_migrations()
    # Check that the migration was applied
    result = temp_duckdb.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='test_table';").fetchall()
    # DuckDB does not have sqlite_master, so use DuckDB's information_schema
    result = temp_duckdb.execute("SELECT table_name FROM information_schema.tables WHERE table_name='test_table';").fetchall()
    assert result, "test_table should exist after migration"
    # Check that migration is recorded
    applied = engine.get_applied_migrations()
    assert "0001_create_table.sql" in applied 