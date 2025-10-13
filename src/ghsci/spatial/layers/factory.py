from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional

from ghsci.settings import settings

from .core import Layer
from .metadata import get_layer_metadata
from .metadata_registry import validate_metadata
from .utils import detect_kind

logger = logging.getLogger(__name__)


def as_layer(
    obj: Any,
    *,
    metadata: Optional[Dict[str, Any]] = None,
    kind: Optional[str] = None,
    schema: Optional[str] = None,
    name: Optional[str] = None,
    target_crs: Optional[str] = None,
    fallback_from_raw: bool = True,
    merge_raw: bool = False,
    validation_mode: str = "lax",
) -> Layer[Any]:
    """Wrap a native object into a Layer, normalizing metadata.

    - If metadata is None and fallback_from_raw is True, try reading embedded metadata from the native object.
    - If metadata is provided and merge_raw is True, merge embedded metadata into provided metadata.
    - Validate (optionally) against resolved schema.
    """
    resolved_kind = kind or detect_kind(obj)

    # Pull global defaults from settings if available
    try:
        defaults = getattr(settings.user, "layers_options", {}) or {}
        if hasattr(defaults, "model_dump"):
            defaults = defaults.model_dump()
        if validation_mode == "lax":
            validation_mode = defaults.get("validation_mode", validation_mode)
        if fallback_from_raw is True:
            fallback_from_raw = defaults.get("fallback_from_raw", fallback_from_raw)
    except Exception:
        pass

    raw_meta: Dict[str, Any] = {}
    if fallback_from_raw or merge_raw:
        try:
            raw_meta = get_layer_metadata(obj) or {}
        except Exception:
            raw_meta = {}

    if metadata is None:
        effective_meta = dict(raw_meta)
        if raw_meta:
            effective_meta.setdefault("_source", "raw-fallback")
    else:
        effective_meta = dict(metadata)
        if merge_raw and raw_meta:
            # provided metadata wins on conflicts
            for k, v in raw_meta.items():
                effective_meta.setdefault(k, v)
            effective_meta.setdefault("_raw_merged", True)

    # Optionally validate (lax by default)
    try:
        effective_meta = validate_metadata(
            effective_meta, schema_name=schema, kind=resolved_kind, mode=validation_mode
        )
    except Exception as e:
        if validation_mode == "strict":
            raise
        logger.warning(f"Layer metadata validation failed (lax mode): {e}")

    # Normalize CRS before wrapping if a target CRS is defined
    try:
        if target_crs is None:
            try:
                from ghsci.settings import settings as _settings

                target_crs = _settings.user.crs
            except Exception:
                target_crs = "EPSG:4326"

        if target_crs:
            from ghsci.spatial.utils.crs_validation import _extract_crs_info as _eci
            from ghsci.spatial.utils.crs_validation import _normalize_crs_string as _ncs
            from ghsci.spatial.utils.crs_validation import _normalize_layer_crs as _nlc

            info = _eci(obj, name or "layer")
            if info.get("has_crs") and info.get("crs_string"):
                current = _ncs(info["crs_string"])
                desired = _ncs(target_crs)
                if current != desired:
                    obj = _nlc(obj, desired, name or "layer")
            elif not info.get("has_crs"):
                obj = _nlc(obj, target_crs, name or "layer")
    except Exception as _crs_err:
        logger.warning(f"CRS normalization skipped for layer '{name}': {_crs_err}")

    return Layer(data=obj, metadata=effective_meta, kind=resolved_kind, name=name)


def to_native(obj_or_layer: Any) -> Any:
    """Return the native payload from a Layer or pass through if already native."""
    if isinstance(obj_or_layer, Layer):
        return obj_or_layer.data
    return obj_or_layer


__all__ = ["as_layer", "to_native"]
