from pathlib import Path
from pydantic_settings import BaseSettings
from pydantic import Field
from typing import List


class CoreConfig(BaseSettings):
    """
    Internal configuration and computed constants.
    Not shown to end users but modifiable by advanced users or env vars.
    """
    PROJECT_ROOT: Path = Field(default_factory=lambda: CoreConfig._project_root())
    working_dir: Path = Field(default_factory=lambda: CoreConfig._project_root() / "working")
    db_dir: Path = Field(default_factory=lambda: CoreConfig._project_root() / "db")
    migrations_dir: Path = Field(default_factory=lambda: CoreConfig._project_root() / "migrations")
    db_url: Path = Field(default_factory=lambda: CoreConfig._project_root() / "db" / "datastore.duckdb")
    db_jobs_url: Path = Field(default_factory=lambda: CoreConfig._project_root() / "db" / "jobs.duckdb")
    logs_dir: Path = Field(default_factory=lambda: CoreConfig._project_root() / "logs")
    output_dir: Path = Field(default_factory=lambda: CoreConfig._project_root() / "output")
    cache_dir: Path = Field(default_factory=lambda: CoreConfig._project_root() / "cache")
    
    # API-specific configurations
    heartbeat_interval: int = Field(default=30, description="WebSocket heartbeat interval in seconds")
    job_queue_maxsize: int = Field(default=1000, description="Maximum size of job queue")
    job_queue_timeout: float = Field(default=0.5, description="Job queue timeout in seconds")
    job_runner_timeout: float = Field(default=5.0, description="Job runner shutdown timeout in seconds")
    log_buffer_flush_interval: float = Field(default=1.0, description="Log buffer flush interval in seconds")
    log_buffer_max_size: int = Field(default=10, description="Maximum log buffer size before flush")
    event_bus_timeout: float = Field(default=1.0, description="Event bus timeout in seconds")
    job_executor_timeout: int = Field(default=1800, description="Job executor timeout in seconds (30 minutes)")
    
    # CORS and API configuration
    cors_origins: List[str] = Field(default=["http://localhost:3000"], description="Allowed CORS origins")
    api_version: str = Field(default="0.1.0", description="API version")
    
    # Model defaults
    indicator_version: str = Field(default="1.0.0", description="Default indicator version")

    @staticmethod
    def _project_root():
        return Path(__file__).resolve().parents[3]

    def model_post_init(self, __context):
        for field in ["working_dir", "db_dir", "migrations_dir", "PROJECT_ROOT", "db_url", "db_jobs_url", "logs_dir", "output_dir", "cache_dir"]:
            path = getattr(self, field)
            if not path.is_absolute():
                setattr(self, field, self.PROJECT_ROOT / path)