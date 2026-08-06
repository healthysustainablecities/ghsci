"""Dependency-neutral domain vocabulary shared across application layers."""

from __future__ import annotations

from typing import Literal

SourceUpdateMode = Literal["use_available", "check_for_updates", "force_redownload"]
RecomputePolicy = Literal["if_changed", "always"]
NetworkProfile = Literal["ghsci_pedestrian", "walking", "cycling", "driving"]
CacheAccessOutcome = Literal["hit", "built", "repaired", "forced"]

__all__ = [
    "CacheAccessOutcome",
    "NetworkProfile",
    "RecomputePolicy",
    "SourceUpdateMode",
]
