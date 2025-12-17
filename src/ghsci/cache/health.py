"""Cache health checks."""

import logging
import shutil
from pathlib import Path
from typing import Any, Dict, Literal, Optional

from ghsci.cache import engines as _engines
from ghsci.cache.config import CacheConfig
from ghsci.cache.metrics import get_cache_metrics

logger = logging.getLogger(__name__)

HealthStatus = Literal["healthy", "degraded", "unhealthy"]


def _get_cache_config() -> CacheConfig:
    """Get cache configuration from CoreConfig (no user config dependency)."""
    from ghsci.settings.core_config import CoreConfig

    return CoreConfig().cache


def _check_disk_space(cache_dir: Path) -> tuple[bool, float]:
    """Check disk space availability.

    Returns:
        tuple: (is_ok, percent_free)
    """
    try:
        stat = shutil.disk_usage(cache_dir)
        total = stat.total
        free = stat.free
        percent_free = (free / total * 100) if total > 0 else 0.0
        return True, percent_free
    except Exception as e:
        logger.warning(f"Failed to check disk space: {e}")
        return False, 0.0


def _check_cache_dir_permissions(cache_dir: Path) -> bool:
    """Check if cache directory is accessible."""
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        test_file = cache_dir / ".test_write"
        test_file.write_text("test")
        test_file.unlink()
        return True
    except Exception as e:
        logger.warning(f"Cache directory not accessible: {e}")
        return False


def _count_artifacts(cache_dir: Path) -> int:
    """Count cache artifacts."""
    try:
        count = 0
        if cache_dir.exists():
            for item in cache_dir.iterdir():
                if item.is_file():
                    count += 1
                elif item.is_dir():
                    # Recursively count in subdirectories
                    count += _count_artifacts(item)
        return count
    except Exception:
        return 0


def _calculate_cache_size(cache_dir: Path) -> int:
    """Calculate total cache size in bytes."""
    try:
        total_size = 0
        if cache_dir.exists():
            for item in cache_dir.rglob("*"):
                if item.is_file():
                    total_size += item.stat().st_size
        return total_size
    except Exception:
        return 0


def health(namespace: Optional[str] = None) -> Dict[str, Any]:
    """Get cache health status.

    Args:
        namespace: Optional namespace to check (None = all)

    Returns:
        Dictionary with health status and details
    """
    config = _get_cache_config()
    cache_dir = config.disk.dir

    # Check disk space
    disk_ok, percent_free = _check_disk_space(cache_dir)
    disk_warning = percent_free < 20.0
    disk_critical = percent_free < 10.0

    # Check permissions
    permissions_ok = _check_cache_dir_permissions(cache_dir)

    # Get metrics
    metrics = get_cache_metrics(namespace=namespace)

    # Calculate error rates
    total_errors = sum(m.get("errors", 0) for m in metrics.values())
    total_ops = sum(
        m.get("hits", 0) + m.get("misses", 0) + m.get("sets", 0)
        for m in metrics.values()
    )
    error_rate = total_errors / total_ops if total_ops > 0 else 0.0

    # Determine overall status
    if not disk_ok or not permissions_ok or disk_critical or error_rate > 0.1:
        status: HealthStatus = "unhealthy"
    elif disk_warning or error_rate > 0.05:
        status = "degraded"
    else:
        status = "healthy"

    # Count artifacts and calculate size
    artifact_count = _count_artifacts(cache_dir)
    cache_size_bytes = _calculate_cache_size(cache_dir)
    cache_size_gb = cache_size_bytes / (1024**3)

    return {
        "status": status,
        "disk": {
            "ok": disk_ok,
            "percent_free": round(percent_free, 2),
            "warning": disk_warning,
            "critical": disk_critical,
        },
        "permissions": {
            "ok": permissions_ok,
        },
        "cache_size_gb": round(cache_size_gb, 2),
        "artifact_count": artifact_count,
        "error_rate": round(error_rate, 4),
        "metrics": metrics,
    }


def cull_disk_caches_if_over_soft_cap() -> dict[str, int]:
    """Cull disk caches when over the configured soft cap.

    Returns:
        Mapping of namespace -> cull_count attempted (best-effort)
    """
    config: CacheConfig = _get_cache_config()
    cache_dir = config.disk.dir
    cache_size_bytes = _calculate_cache_size(cache_dir)
    soft_cap_bytes = int(config.disk.size_gb_soft_cap * (1024**3))

    culled: dict[str, int] = {}
    if cache_size_bytes <= soft_cap_bytes:
        return culled

    # Best-effort: call cull() on all active disk caches
    for namespace, cache in getattr(_engines, "_disk_caches", {}).items():
        try:
            if hasattr(cache, "_cache") and hasattr(cache._cache, "cull"):
                cache._cache.cull()
                culled[namespace] = culled.get(namespace, 0) + 1
        except Exception:
            # Continue with other caches
            pass
    return culled
