from pathlib import Path
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings


class CoreConfig(BaseSettings):
    """
    Core system configuration and computed constants.
    System-managed paths and internal settings not exposed to end users.
    """

    PROJECT_ROOT: Path = Field(default_factory=lambda: CoreConfig._project_root())
    working_dir: Path = Field(
        default_factory=lambda: CoreConfig._project_root() / "working"
    )
    db_dir: Path = Field(default_factory=lambda: CoreConfig._project_root() / "db")
    migrations_dir: Path = Field(
        default_factory=lambda: CoreConfig._project_root() / "migrations"
    )
    db_url: Path = Field(
        default_factory=lambda: CoreConfig._project_root() / "db" / "datastore.duckdb"
    )
    db_jobs_url: Path = Field(
        default_factory=lambda: CoreConfig._project_root() / "db" / "jobs.duckdb"
    )
    logs_dir: Path = Field(default_factory=lambda: CoreConfig._project_root() / "logs")
    cache_dir: Path = Field(
        default_factory=lambda: CoreConfig._project_root() / "cache"
    )

    # Projects root (multi-project support)
    # Can be overridden via env var PROJECTS_ROOT
    projects_root: Path = Field(
        default_factory=lambda: CoreConfig._project_root() / "projects",
        description="Root directory containing all project subdirectories.",
    )

    # Core system directories (moved from UserConfig)
    data_dir: Path = Field(
        default_factory=lambda: CoreConfig._project_root() / "data",
        description="Input data storage directory.",
    )
    output_dir: Path = Field(
        default_factory=lambda: CoreConfig._project_root() / "output",
        description="Analysis output storage directory.",
    )
    osm_dir: Path = Field(
        default_factory=lambda: CoreConfig._data_dir() / "osm",
        description="OSM data processing directory.",
    )
    population_dir: Path = Field(
        default_factory=lambda: CoreConfig._data_dir() / "population",
        description="Population data storage directory.",
    )

    # API-specific configurations
    heartbeat_interval: int = Field(
        default=30, description="SSE heartbeat interval in seconds"
    )
    job_queue_maxsize: int = Field(
        default=1000, description="Maximum size of job queue"
    )
    job_queue_timeout: float = Field(
        default=0.5, description="Job queue timeout in seconds"
    )
    job_runner_timeout: float = Field(
        default=5.0, description="Job runner shutdown timeout in seconds"
    )
    log_buffer_flush_interval: float = Field(
        default=1.0, description="Log buffer flush interval in seconds"
    )
    log_buffer_max_size: int = Field(
        default=10, description="Maximum log buffer size before flush"
    )
    event_bus_timeout: float = Field(
        default=1.0, description="Event bus timeout in seconds"
    )
    job_executor_timeout: int = Field(
        default=1800, description="Job executor timeout in seconds (30 minutes)"
    )

    # CORS and API configuration
    cors_origins: List[str] = Field(
        default=[
            "http://localhost:3000",
            "http://localhost:3001",
            "http://localhost:5173",
            "null",  # Allow file:// protocol for testing
        ],
        description="Allowed CORS origins",
    )
    api_version: str = Field(default="0.1.0", description="API version")

    # Model defaults
    indicator_version: str = Field(
        default="1.0.0", description="Default indicator version"
    )

    # Vector tiles configuration (dynamic MVT endpoint)
    vector_tile_ttl_seconds: int = Field(
        default=300, description="Cache TTL for dynamic vector tiles (seconds)"
    )
    vector_tile_max_features: int = Field(
        default=50000,
        description="Soft cap for features per tile before increasing simplification",
    )
    vector_tile_minzoom: int = Field(default=0, description="Minimum zoom supported")
    vector_tile_maxzoom: int = Field(default=16, description="Maximum zoom supported")

    @staticmethod
    def _project_root():
        return Path(__file__).resolve().parents[3]

    @staticmethod
    def _data_dir():
        return CoreConfig._project_root() / "data"

    def model_post_init(self, __context):
        for field in [
            "working_dir",
            "db_dir",
            "migrations_dir",
            "PROJECT_ROOT",
            "db_url",
            "db_jobs_url",
            "logs_dir",
            "output_dir",
            "cache_dir",
            "data_dir",
            "osm_dir",
            "population_dir",
            "projects_root",
        ]:
            path = getattr(self, field)
            if not path.is_absolute():
                setattr(self, field, self.PROJECT_ROOT / path)

        # Ensure projects_root exists (bootstrap-friendly)
        if not self.projects_root.exists():
            self.projects_root.mkdir(parents=True, exist_ok=True)
