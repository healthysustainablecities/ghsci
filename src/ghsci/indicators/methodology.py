"""Methodology versioning: one project switch, one frozen policy object.

The independent review requires several science-changing fixes (symmetric
connectors, offset unit scaling, component retention, edge-intersection
truncation, junction dedup, GTFS service-coverage gating, entrance-first
open-space access, all-origins grid support). Each changes published numbers,
so none may land as a silent behavior change. They all hang off ONE
project-level switch — ``ProjectConfig.methodology`` — resolved here into a
frozen ``MethodologyPolicy`` whose per-behavior fields kernels and loaders
branch on. Nothing branches on the version string twice.

Version identity flows into every result set through ``parameters_json``:
``IndicatorWorker`` merges ``{"methodology": <version>}`` into the validated
params AFTER model validation (indicator param models are ``extra="forbid"``)
and ONLY for non-default versions — so ``legacy_v0`` result sets, params,
hashes and fingerprints stay byte-identical to the pre-versioning era, and the
ABSENCE of the key means ``legacy_v0`` by definition. A methodology change
therefore mints new result sets and supersedes old ones through the existing
status machinery; no schema change, no new lineage table.

``legacy_v0`` is frozen: it reproduces the pre-review pipeline exactly and is
pinned by parity fixtures. ``v1`` fields are switched on by their own PRs; a
field listed here before its implementing PR lands simply has no reader yet.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

MethodologyVersion = Literal["legacy_v0", "v1"]

#: The version whose result sets carry NO ``methodology`` key (byte-identical
#: to the pre-versioning era). Only non-default versions are stamped.
#:
#: **This is not the product default, and it never moves.** It is a statement
#: about history: an absent key means ``legacy_v0`` by definition, so
#: re-pointing this at ``v1`` would reinterpret every result set ever written
#: under v0 as a v1 result, and would stop stamping the version onto the rows
#: that actually need it. What a NEW project computes is
#: ``ProjectConfig.methodology``'s default, which is free to move and is the
#: only one of the two that should. The invariant is pinned by
#: ``test_the_stamping_sentinel_is_not_the_product_default``.
DEFAULT_METHODOLOGY: MethodologyVersion = "legacy_v0"


@dataclass(frozen=True)
class MethodologyPolicy:
    """Per-behavior science switches, resolved once from the version string."""

    version: MethodologyVersion
    connector_charging: bool
    """Charge the perpendicular origin/destination connector symmetrically."""
    offset_unit_scaling: bool
    """Scale planar along-edge offsets into the geodesic edge-weight metric."""
    max_snap_m: float | None
    """Cap on connector snap distance; beyond it, explicit low-confidence
    states instead of silent teleporting. ``None`` = unbounded (v0)."""
    component_min_nodes: int | None
    """Retain every weak component with at least this many nodes at the final
    network stage. ``None`` = largest-component-only (v0)."""
    edge_intersection_truncation: bool
    """AOI truncation keeps edges whose GEOMETRY intersects the region (with
    boundary nodes) instead of requiring both endpoints inside."""
    dedup_junctions: bool
    """Drop geometrically-coincident junction sample points."""
    gtfs_coverage_gate: float | None
    """Minimum served-days/requested-days fraction for a stop to satisfy
    headway predicates. ``None`` = served-dates-only mean (v0)."""
    entrance_first: bool
    """Open-space access via entrance hierarchy (crossings → mapped entrances
    → flagged boundary fallback) instead of flat boundary sampling."""
    all_origin_grid: bool
    """Grid accessibility from ALL on-network street-sample origins with
    explicit cell aggregation, instead of one representative point per cell."""


_POLICIES: dict[str, MethodologyPolicy] = {
    "legacy_v0": MethodologyPolicy(
        version="legacy_v0",
        connector_charging=False,
        offset_unit_scaling=False,
        max_snap_m=None,
        component_min_nodes=None,
        edge_intersection_truncation=False,
        dedup_junctions=False,
        gtfs_coverage_gate=None,
        entrance_first=False,
        all_origin_grid=False,
    ),
    "v1": MethodologyPolicy(
        version="v1",
        connector_charging=True,
        offset_unit_scaling=True,
        max_snap_m=500.0,
        component_min_nodes=20,
        edge_intersection_truncation=True,
        dedup_junctions=True,
        gtfs_coverage_gate=0.8,
        entrance_first=True,
        all_origin_grid=True,
    ),
}


def resolve_methodology(version: str) -> MethodologyPolicy:
    """The frozen policy for ``version``, or raise naming the known ones."""
    try:
        return _POLICIES[version]
    except KeyError:
        raise ValueError(
            f"unknown methodology {version!r}; known versions are {sorted(_POLICIES)}"
        ) from None


__all__ = [
    "DEFAULT_METHODOLOGY",
    "MethodologyPolicy",
    "MethodologyVersion",
    "resolve_methodology",
]
