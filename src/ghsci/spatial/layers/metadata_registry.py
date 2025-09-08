from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

try:
    import yaml  # type: ignore
except Exception:  # pragma: no cover - yaml is optional; json is enough
    yaml = None  # type: ignore

try:
    from jsonschema import Draft202012Validator  # type: ignore
except Exception:  # pragma: no cover - validation can be optional
    Draft202012Validator = None  # type: ignore


logger = logging.getLogger(__name__)


_SCHEMAS: Dict[str, Dict[str, Any]] = {}


def register_schema(name: str, schema: Dict[str, Any]) -> None:
    _SCHEMAS[name] = schema


def get_schema(
    name: Optional[str], *, kind: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    if name is not None and name in _SCHEMAS:
        return _SCHEMAS[name]
    # fall back to kind defaults if provided, e.g. vector.base
    if kind is not None:
        fallback_name = f"{kind}.base"
        return _SCHEMAS.get(fallback_name)
    return None


def load_schemas_from_dir(path: str | Path) -> int:
    """Load JSON/YAML schemas from a directory.

    Returns number of schemas loaded.
    """
    p = Path(path)
    if not p.exists() or not p.is_dir():
        return 0

    count = 0
    for file in p.iterdir():
        if not file.is_file():
            continue
        try:
            if file.suffix.lower() in {".json"}:
                schema = json.loads(file.read_text())
            elif file.suffix.lower() in {".yml", ".yaml"} and yaml is not None:
                schema = yaml.safe_load(file.read_text())
            else:
                continue
            name = schema.get("$id") or file.stem
            if isinstance(name, str):
                register_schema(name, schema)
                count += 1
        except Exception as e:  # pragma: no cover - robust loader
            logger.warning(f"Failed to load schema from {file}: {e}")
    return count


def validate_metadata(
    metadata: Dict[str, Any],
    *,
    schema_name: Optional[str],
    kind: Optional[str],
    mode: str = "lax",
) -> Dict[str, Any]:
    """Validate metadata against the resolved schema.

    Modes:
    - lax (default): log warnings; return metadata unchanged on errors
    - strict: raise on validation errors
    If no validator available or no schema resolved, returns metadata unchanged.
    """
    schema = get_schema(schema_name, kind=kind)
    if not schema or Draft202012Validator is None:
        return metadata

    try:
        validator = Draft202012Validator(schema)
    except Exception:
        # invalid schema or validator missing
        return metadata

    errors = sorted(validator.iter_errors(metadata), key=lambda e: e.path)
    if not errors:
        return metadata

    msg = "; ".join([f"{list(e.path)}: {e.message}" for e in errors])
    if mode == "strict":
        raise ValueError(
            f"Layer metadata does not conform to schema '{schema_name or kind}': {msg}"
        )
    logger.warning(
        f"Layer metadata validation warnings for schema '{schema_name or kind}': {msg}"
    )
    # Lax: we could try to drop offending keys, but error locations may be nested.
    # Keep metadata unchanged to avoid silent data loss.
    return metadata


__all__ = [
    "register_schema",
    "get_schema",
    "load_schemas_from_dir",
    "validate_metadata",
]
