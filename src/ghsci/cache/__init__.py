"""Durable cache coordination for source and derived geospatial artifacts."""

from ghsci.cache.artifacts import (
    CACHE_MANIFEST_NAME,
    ArtifactCache,
    VerifiedArtifact,
    artifact_cache_for,
    close_artifact_caches,
)
from ghsci.cache.sources import close_source_catalogs


def close_cache_services() -> None:
    """Close all process-local SQLite cache services."""

    close_artifact_caches()
    close_source_catalogs()


__all__ = [
    "CACHE_MANIFEST_NAME",
    "ArtifactCache",
    "VerifiedArtifact",
    "artifact_cache_for",
    "close_cache_services",
]
