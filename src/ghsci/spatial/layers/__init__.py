from __future__ import annotations

from pathlib import Path

# Ensure built-in Layer metadata schemas are available when the package is imported,
# so the library works without a single entrypoint.
try:
    from .metadata_registry import load_schemas_from_dir

    _builtin_schemas_dir = Path(__file__).resolve().parent / "schemas"
    load_schemas_from_dir(_builtin_schemas_dir)
except Exception:
    # Best-effort; absence of schemas should not prevent library usage
    pass

__all__ = []


