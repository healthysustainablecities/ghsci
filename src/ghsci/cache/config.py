"""Cache configuration schema using Pydantic."""

import os
from pathlib import Path
from typing import Dict, Optional

from pydantic import BaseModel, Field, field_validator


def _default_cache_dir() -> Path:
    """Get default cache directory without importing CoreConfig (avoids circular import).

    Priority:
    1. GHSCI_CACHE_DIR environment variable (if set)
    2. Relative path "./cache" (resolved to absolute by CoreConfig.model_post_init)
    """
    # Check for environment variable override
    if cache_dir := os.environ.get("GHSCI_CACHE_DIR"):
        return Path(cache_dir).absolute()

    # Use a relative path that will be resolved to absolute in CoreConfig.model_post_init
    return Path("./cache")


class MemoryCacheConfig(BaseModel):
    """Memory cache configuration per namespace."""

    maxsize: int = Field(default=128, description="Maximum number of entries")
    ttl_seconds: Optional[int] = Field(
        default=None, description="Time-to-live in seconds (None = no expiry)"
    )


class DiskCacheConfig(BaseModel):
    """Disk cache configuration."""

    dir: Path = Field(
        default_factory=_default_cache_dir,
        description="Cache directory path",
    )
    size_gb_soft_cap: float = Field(
        default=5.0, description="Soft cap for cache size in GB"
    )
    eviction_target_percent: float = Field(
        default=80.0,
        description="Target percentage to evict down to when soft cap is exceeded",
    )

    @field_validator("size_gb_soft_cap")
    @classmethod
    def validate_size_gb_soft_cap(cls, v: float) -> float:
        """Validate that size_gb_soft_cap is positive."""
        if v <= 0:
            raise ValueError("size_gb_soft_cap must be greater than 0")
        return v

    @field_validator("eviction_target_percent")
    @classmethod
    def validate_eviction_target_percent(cls, v: float) -> float:
        """Validate that eviction_target_percent is between 0 and 100."""
        if not 0 < v < 100:
            raise ValueError("eviction_target_percent must be between 0 and 100")
        return v


class ArtifactConfig(BaseModel):
    """Artifact storage configuration."""

    enable: bool = Field(default=True, description="Enable artifact storage")
    compression: str = Field(
        default="lzw", description="Compression algorithm (lzw, deflate, etc.)"
    )


class CacheConfig(BaseModel):
    """Main cache configuration."""

    memory: Dict[str, MemoryCacheConfig] = Field(
        default_factory=dict,
        description="Memory cache config per namespace",
    )
    disk: DiskCacheConfig = Field(
        default_factory=DiskCacheConfig, description="Disk cache configuration"
    )
    namespaces: list[str] = Field(
        default_factory=lambda: [
            "osm_graph",
            "overpass",
            "population",
            "indicators",
            "tile_raster",
            "tile_vector",
            "mvt_tiles",
            "spatial",
        ],
        description="List of allowed cache namespaces",
    )
    artifact: ArtifactConfig = Field(
        default_factory=ArtifactConfig, description="Artifact storage configuration"
    )

    def get_memory_config(self, namespace: str) -> MemoryCacheConfig:
        """Get memory cache config for namespace, with defaults."""
        if namespace in self.memory:
            return self.memory[namespace]
        # Defaults: small for tiles, larger for graphs
        if namespace in ("tile_raster", "tile_vector"):
            return MemoryCacheConfig(maxsize=500, ttl_seconds=300)
        return MemoryCacheConfig(maxsize=32, ttl_seconds=None)
