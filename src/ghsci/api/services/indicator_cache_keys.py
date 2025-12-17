from __future__ import annotations

import json
from typing import Any, Dict

from ghsci.cache import build_key
from ghsci.spatial.indicators.registry import get_indicator_schema


def _stable_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def build_indicator_cache_key(
    indicator_id: str,
    *,
    spec: Dict[str, Any],
    context: Dict[str, Any],
    version: str = "1",
) -> str:
    """
    Deterministic cache key for an indicator execution.

    This key is used for artifact reuse. It must remain stable across:
    - planner
    - scheduler/executor

    Inputs included:
    - indicator_id + schema version
    - parameters/layers from spec
    - context snapshot (region/crs/project_id etc.)
    """
    schema = get_indicator_schema(indicator_id)
    params: Dict[str, Any] = {
        "operation": f"indicator_{indicator_id}",
        "schema_version": getattr(schema, "version", None),
        "parameters": spec.get("parameters") or {},
        "layers": spec.get("layers") or {},
        "context": context or {},
    }

    # Normalize nested structures into stable strings so build_key is deterministic
    normalized = {
        k: (_stable_json(v) if isinstance(v, (dict, list)) else v)
        for k, v in params.items()
    }
    return build_key(domain="indicators", params=normalized, version=version)
