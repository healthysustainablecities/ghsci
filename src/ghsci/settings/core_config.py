from pathlib import Path
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings

from ghsci.cache.config import CacheConfig


class CoreConfig(BaseSettings):
    """
    Core system configuration and computed constants.
    System-managed paths and internal settings not exposed to end users.
    """

    project_root: Path = Field(default_factory=lambda: CoreConfig._project_root())
    working_dir: Path = Field(
        default_factory=lambda: CoreConfig._project_root() / "working"
    )
    db_dir: Path = Field(default_factory=lambda: CoreConfig._project_root() / "db")
    migrations_dir: Path = Field(
        default_factory=lambda: CoreConfig._project_root() / "migrations"
    )
    # Global orchestration database (runs/tasks/artifacts/jobs/projects metadata).
    # NOTE: Project-scoped spatial/tabular data lives in per-project DB files under projects_root.
    db_url: Path = Field(
        default_factory=lambda: CoreConfig._project_root()
        / "db"
        / "orchestrator.duckdb"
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
    job_executor_timeout: int = Field(
        default=1800, description="Job executor timeout in seconds (30 minutes)"
    )

    # CORS and API configuration
    cors_origins: List[str] = Field(
        default=[
            "http://localhost:3000",
            "http://localhost:3001",
            "http://localhost:3004",
            "http://localhost:3006",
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
        default=1800, description="Cache TTL for dynamic vector tiles (seconds)"
    )
    vector_tile_max_features: int = Field(
        default=50000,
        description="Soft cap for features per tile before increasing simplification",
    )
    vector_tile_minzoom: int = Field(default=0, description="Minimum zoom supported")
    vector_tile_maxzoom: int = Field(default=18, description="Maximum zoom supported")

    # Tile cache configuration
    tile_cache_memory_size: int = Field(
        default=500, description="Number of tiles to cache in memory (L1 cache)"
    )
    tile_cache_memory_ttl: int = Field(
        default=3600, description="Memory cache TTL in seconds (default 1 hour)"
    )
    tile_cache_disk_ttl: int = Field(
        default=86400, description="Disk cache TTL in seconds (default 24 hours)"
    )

    # Strict spatial processing policy
    strict_cropping: bool = Field(
        default=True,
        description=(
            "When enabled, cropping that results in empty data fails with an error. "
            "Applies to vector, raster, and network layers."
        ),
    )

    # Cache configuration
    cache: CacheConfig = Field(
        default_factory=CacheConfig,
        description="Cache system configuration",
    )

    @staticmethod
    def _project_root():
        return Path(__file__).resolve().parents[3]

    @staticmethod
    def _data_dir():
        """Get default data directory (static, no database queries).

        Returns the global data directory. Project-specific data directories
        are resolved at runtime via loader functions, not during config init.
        """
        return CoreConfig._project_root() / "data"

    def model_post_init(self, __context):
        for field in [
            "working_dir",
            "db_dir",
            "migrations_dir",
            "project_root",
            "db_url",
            "logs_dir",
            "cache_dir",
            "data_dir",
            "osm_dir",
            "population_dir",
            "projects_root",
        ]:
            path = getattr(self, field)
            if not path.is_absolute():
                setattr(self, field, self.project_root / path)

        # Ensure projects_root exists (bootstrap-friendly)
        if not self.projects_root.exists():
            self.projects_root.mkdir(parents=True, exist_ok=True)

        # Resolve cache.disk.dir if it's relative (to avoid circular import in cache/config.py)
        if hasattr(self.cache, "disk") and hasattr(self.cache.disk, "dir"):
            cache_disk_dir = self.cache.disk.dir
            if not cache_disk_dir.is_absolute():
                self.cache.disk.dir = self.project_root / cache_disk_dir


def get_db_url() -> str:
    """Get the orchestration database URL from a minimal CoreConfig instance.

    This function avoids full settings initialization to prevent circular imports.
    It creates a temporary CoreConfig object just to resolve the db_url.
    """
    return str(CoreConfig().db_url)
