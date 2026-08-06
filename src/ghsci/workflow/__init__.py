"""Server-owned project workflow (ADR 0003).

The scheduler asks :mod:`ghsci.workflow.registry` what phases exist rather than
branching on their names, so adding one is a registry entry.
"""

from __future__ import annotations

from ghsci.workflow.registry import (
    PhaseDefinition,
    PhaseRegistry,
    RegistryError,
    build_default_registry,
)

__all__ = [
    "PhaseDefinition",
    "PhaseRegistry",
    "RegistryError",
    "build_default_registry",
]
