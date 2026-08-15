"""Deterministic, dependency-free street-network backend rollout policy."""

from __future__ import annotations

import hashlib
from typing import Literal

NetworkBackend = Literal["legacy_osmnx_xml", "columnar_v1"]
RolloutMode = Literal["configured", "legacy_osmnx_xml", "columnar_v1", "canary"]


def select_network_backend(
    *,
    project_id: str,
    configured: NetworkBackend,
    mode: RolloutMode,
    canary_percent: int,
    salt: str,
) -> NetworkBackend:
    """Select a stable backend; canary assignment is independent of Python hash."""
    if mode == "configured":
        return configured
    if mode in ("legacy_osmnx_xml", "columnar_v1"):
        return mode
    digest = hashlib.sha256(f"{salt}:{project_id}".encode()).digest()
    bucket = int.from_bytes(digest[:8], "big") % 100
    return "columnar_v1" if bucket < canary_percent else "legacy_osmnx_xml"
