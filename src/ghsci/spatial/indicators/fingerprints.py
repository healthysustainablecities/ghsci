from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional


def stable_json(obj: Any) -> str:
    """Stable JSON serialization for fingerprints and cache keys."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def short_hash(text: str, *, n: int = 8) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


@dataclass(frozen=True)
class LayerFingerprint:
    """Stable identifier for a logical layer input."""

    value: str

    def short(self, n: int = 8) -> str:
        return short_hash(self.value, n=n)


def fingerprint_file(path: str | Path) -> LayerFingerprint:
    p = Path(path)
    try:
        st = p.stat()
        payload = {
            "type": "file",
            "path": str(p.resolve()),
            "size": int(st.st_size),
            "mtime_ns": int(st.st_mtime_ns),
        }
    except Exception:
        payload = {"type": "file", "path": str(p)}
    return LayerFingerprint(stable_json(payload))


def fingerprint_service(
    *, service_url: str, query: Optional[Mapping[str, Any]]
) -> LayerFingerprint:
    payload = {
        "type": "service",
        "service_url": str(service_url),
        "query": dict(query or {}),
    }
    return LayerFingerprint(stable_json(payload))


def fingerprint_database(
    *, connection: str, query: Optional[Mapping[str, Any]]
) -> LayerFingerprint:
    payload = {
        "type": "database",
        "connection": str(connection),
        "query": dict(query or {}),
    }
    return LayerFingerprint(stable_json(payload))
