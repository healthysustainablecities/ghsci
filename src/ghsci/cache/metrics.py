"""Cache metrics and observability."""

import logging
import threading
import time
from collections import defaultdict
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# In-memory counters per namespace
_hits: dict[str, int] = defaultdict(int)
_misses: dict[str, int] = defaultdict(int)
_sets: dict[str, int] = defaultdict(int)
_evictions: dict[str, int] = defaultdict(int)
_errors: dict[str, int] = defaultdict(int)

# Latency tracking
_latencies: dict[str, list[float]] = defaultdict(list)
_max_latency_samples = 1000  # Keep last 1000 samples per namespace

# Bytes tracking
_bytes_read: dict[str, int] = defaultdict(int)
_bytes_written: dict[str, int] = defaultdict(int)

_metrics_lock = threading.Lock()


def record_cache_hit(namespace: str, key: str) -> None:
    """Record a cache hit."""
    with _metrics_lock:
        _hits[namespace] += 1


def record_cache_miss(namespace: str, key: str) -> None:
    """Record a cache miss."""
    with _metrics_lock:
        _misses[namespace] += 1


def record_cache_set(namespace: str, key: str) -> None:
    """Record a cache set operation."""
    with _metrics_lock:
        _sets[namespace] += 1


def record_cache_eviction(namespace: str, reason: str = "size") -> None:
    """Record a cache eviction."""
    with _metrics_lock:
        _evictions[namespace] += 1


def record_cache_error(namespace: str, error_type: str = "unknown") -> None:
    """Record a cache error."""
    with _metrics_lock:
        _errors[namespace] += 1


def record_latency(namespace: str, latency_ms: float) -> None:
    """Record operation latency in milliseconds."""
    with _metrics_lock:
        latencies = _latencies[namespace]
        latencies.append(latency_ms)
        # Keep only last N samples
        if len(latencies) > _max_latency_samples:
            latencies.pop(0)


def record_bytes_read(namespace: str, bytes_count: int) -> None:
    """Record bytes read from cache."""
    with _metrics_lock:
        _bytes_read[namespace] += bytes_count


def record_bytes_written(namespace: str, bytes_count: int) -> None:
    """Record bytes written to cache."""
    with _metrics_lock:
        _bytes_written[namespace] += bytes_count


def _calculate_percentile(values: list[float], percentile: float) -> float:
    """Calculate percentile from sorted list."""
    if not values:
        return 0.0
    sorted_values = sorted(values)
    index = int(len(sorted_values) * percentile / 100.0)
    index = min(index, len(sorted_values) - 1)
    return sorted_values[index]


def get_cache_metrics(namespace: Optional[str] = None) -> Dict[str, Any]:
    """Get cache metrics for namespace or all namespaces.

    Args:
        namespace: Optional namespace to filter (None = all)

    Returns:
        Dictionary with metrics
    """
    with _metrics_lock:
        if namespace:
            namespaces = [namespace]
        else:
            namespaces = set(
                list(_hits.keys()) + list(_misses.keys()) + list(_sets.keys())
            )

        metrics = {}
        for ns in namespaces:
            hits = _hits.get(ns, 0)
            misses = _misses.get(ns, 0)
            total = hits + misses
            hit_rate = hits / total if total > 0 else 0.0

            latencies = _latencies.get(ns, [])
            p50 = _calculate_percentile(latencies, 50) if latencies else 0.0
            p95 = _calculate_percentile(latencies, 95) if latencies else 0.0
            p99 = _calculate_percentile(latencies, 99) if latencies else 0.0

            metrics[ns] = {
                "hits": hits,
                "misses": misses,
                "sets": _sets.get(ns, 0),
                "evictions": _evictions.get(ns, 0),
                "errors": _errors.get(ns, 0),
                "hit_rate": round(hit_rate, 4),
                "latency_ms": {
                    "p50": round(p50, 2),
                    "p95": round(p95, 2),
                    "p99": round(p99, 2),
                },
                "bytes_read": _bytes_read.get(ns, 0),
                "bytes_written": _bytes_written.get(ns, 0),
            }

        return metrics


def reset_cache_metrics(namespace: Optional[str] = None) -> None:
    """Reset cache metrics for namespace or all namespaces."""
    with _metrics_lock:
        if namespace:
            _hits.pop(namespace, None)
            _misses.pop(namespace, None)
            _sets.pop(namespace, None)
            _evictions.pop(namespace, None)
            _errors.pop(namespace, None)
            _latencies.pop(namespace, None)
            _bytes_read.pop(namespace, None)
            _bytes_written.pop(namespace, None)
        else:
            _hits.clear()
            _misses.clear()
            _sets.clear()
            _evictions.clear()
            _errors.clear()
            _latencies.clear()
            _bytes_read.clear()
            _bytes_written.clear()
