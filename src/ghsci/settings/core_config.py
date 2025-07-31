from pathlib import Path

class CoreConfig:
    """
    Core configuration settings that should not be changed by the user.
    All paths are absolute and based on the project root.
    """
    PROJECT_ROOT = Path(__file__).resolve().parents[3]
    
    working_dir = PROJECT_ROOT / "working"
    output_dir = PROJECT_ROOT / "output"
    db_dir = PROJECT_ROOT / "db"
    migrations_dir = PROJECT_ROOT / "migrations"
    db_url = db_dir / "datastore.duckdb" 