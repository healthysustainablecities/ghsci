from pathlib import Path
from pydantic_settings import BaseSettings
from pydantic import Field


class CoreConfig(BaseSettings):
    """
    Internal configuration and computed constants.
    Not shown to end users but modifiable by advanced users or env vars.
    """
    PROJECT_ROOT: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[3])
    working_dir: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[3] / "working")
    db_dir: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[3] / "db")
    migrations_dir: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[3] / "migrations")
    db_url: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[3] / "db" / "datastore.duckdb")

    def model_post_init(self, __context):
        for field in ["working_dir", "db_dir", "migrations_dir", "PROJECT_ROOT"]:
            path = getattr(self, field)
            if not path.is_absolute():
                setattr(self, field, self.PROJECT_ROOT / path)