from __future__ import annotations

from pathlib import Path


def safe_path_component(name: str, fallback: str = "default") -> str:
    """Return a filesystem-safe path component.

    Keeps alphanumeric, dot, dash, underscore. Returns fallback if empty.
    """
    if not name:
        return fallback
    cleaned = "".join(c for c in name if c.isalnum() or c in "._-")
    return cleaned or fallback


def is_safe_child(base: Path, target: Path) -> bool:
    """Verify target is within base directory after resolution."""
    try:
        return target.resolve().is_relative_to(base.resolve())
    except Exception:
        return False
