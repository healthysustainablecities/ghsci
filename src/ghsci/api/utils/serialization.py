from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def ensure_jsonable(obj: Any) -> Any:
    """Recursively convert objects to JSON-serializable forms.

    - Dict: convert values
    - List/Tuple: convert items
    - Path-like: stringify
    - Fallback: return as-is
    """
    try:
        # Pydantic models (v2: model_dump, v1: dict)
        if hasattr(obj, "model_dump"):
            try:
                return ensure_jsonable(obj.model_dump(mode="json"))  # type: ignore[attr-defined]
            except Exception:
                return ensure_jsonable(obj.model_dump())  # type: ignore[attr-defined]
        if hasattr(obj, "dict"):
            return ensure_jsonable(obj.dict())  # type: ignore[attr-defined]

        # Path-like protocol
        if hasattr(obj, "__fspath__"):
            return str(obj)  # Path or path-like
    except Exception:
        pass

    if isinstance(obj, dict):
        return {k: ensure_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [ensure_jsonable(v) for v in obj]
    return obj


def stable_json_sha256(obj: Any) -> str:
    """Compute a stable SHA256 hash of a JSON-able object.

    - Ensures deterministic key ordering
    - Uses compact separators
    - Avoids ASCII escaping (so the same logical config hashes the same way)
    """
    payload = json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
