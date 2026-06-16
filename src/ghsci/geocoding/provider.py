"""Shared geocoder factory for API and apply-time region resolution."""

from __future__ import annotations

import threading
from typing import Any

from ghsci.caching import get_cache
from ghsci.geocoding import GeocodingService
from ghsci.geocoding.nominatim import NominatimGeocoder
from ghsci.settings.deployment import DeploymentConfig

_LOCK = threading.Lock()
_REGION_GEOCODER: GeocodingService | None = None
_REGION_GEOCODER_KEY: tuple[Any, ...] | None = None


def _settings_key(deployment: DeploymentConfig) -> tuple[Any, ...]:
    cfg = deployment.geocoding
    cache = deployment.cache
    return (
        cfg.endpoint,
        cfg.user_agent,
        cfg.timeout_s,
        cfg.max_results,
        cfg.min_interval_s,
        cfg.max_retries,
        # Rebuild the singleton if cache config changes (so disabling/relocating
        # the cache takes effect without a process restart).
        cache.enabled,
        str(cache.dir),
        cache.geocoding.backend,
        cache.geocoding.ttl_s,
    )


def region_geocoder_from_deployment(
    deployment: DeploymentConfig | None = None,
) -> GeocodingService:
    """Return the per-process region geocoder singleton (with a persistent
    geocoding result cache — Nominatim's policy requires caching)."""
    global _REGION_GEOCODER, _REGION_GEOCODER_KEY

    deployment = deployment or DeploymentConfig()
    cfg = deployment.geocoding
    key = _settings_key(deployment)
    with _LOCK:
        if _REGION_GEOCODER is not None and _REGION_GEOCODER_KEY == key:
            return _REGION_GEOCODER
        _REGION_GEOCODER = NominatimGeocoder(
            endpoint=cfg.endpoint,
            user_agent=cfg.user_agent,
            timeout_s=cfg.timeout_s,
            max_results=cfg.max_results,
            min_interval_s=cfg.min_interval_s,
            max_retries=cfg.max_retries,
            cache=get_cache("geocoding", deployment),
        )
        _REGION_GEOCODER_KEY = key
        return _REGION_GEOCODER


__all__ = ["region_geocoder_from_deployment"]
