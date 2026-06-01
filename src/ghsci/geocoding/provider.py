"""Shared geocoder factory for API and apply-time region resolution."""

from __future__ import annotations

import threading
from typing import Any

from ghsci.geocoding import GeocodingService
from ghsci.geocoding.nominatim import NominatimGeocoder
from ghsci.settings.deployment import DeploymentConfig

_LOCK = threading.Lock()
_REGION_GEOCODER: GeocodingService | None = None
_REGION_GEOCODER_KEY: tuple[Any, ...] | None = None


def _settings_key(cfg: Any) -> tuple[Any, ...]:
    return (
        cfg.endpoint,
        cfg.user_agent,
        cfg.timeout_s,
        cfg.max_results,
        cfg.min_interval_s,
        cfg.max_retries,
    )


def region_geocoder_from_deployment(
    deployment: DeploymentConfig | None = None,
) -> GeocodingService:
    """Return the per-process region geocoder singleton."""
    global _REGION_GEOCODER, _REGION_GEOCODER_KEY

    cfg = (deployment or DeploymentConfig()).geocoding
    key = _settings_key(cfg)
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
        )
        _REGION_GEOCODER_KEY = key
        return _REGION_GEOCODER


__all__ = ["region_geocoder_from_deployment"]
