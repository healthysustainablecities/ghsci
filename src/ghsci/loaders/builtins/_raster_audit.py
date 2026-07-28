"""Runtime structural conservation audit for canonical count allocation."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

ALIGNED_ATOL = 1e-6
ALIGNED_RTOL = 1e-10
OFF_FRAME_ATOL = 1e-6
OFF_FRAME_RTOL = 1e-7
AUDIT_ZONE_CELLS = 100  # 10 km at g1's 100 m grain


@dataclass(frozen=True)
class ZoneAudit:
    zone: str
    allocated: float
    reference: float
    absolute_error: float
    relative_error: float
    passed: bool


@dataclass(frozen=True)
class AllocationAudit:
    allocation_path: str
    candidate_cells: int
    participating_cells: int
    allocated_total: float
    reference_total: float
    absolute_error: float
    relative_error: float
    atol: float
    rtol: float
    zones: tuple[ZoneAudit, ...]
    passed: bool

    def manifest(self) -> dict[str, Any]:
        return asdict(self)


class AllocationConservationError(ValueError):
    def __init__(self, audit: AllocationAudit) -> None:
        self.details_json = {"allocation_audit": audit.manifest()}
        failed = [zone.zone for zone in audit.zones if not zone.passed]
        super().__init__(
            "RasterGridLoader: canonical allocation failed conservation: "
            f"path={audit.allocation_path}, allocated={audit.allocated_total:.12g}, "
            f"reference={audit.reference_total:.12g}, "
            f"absolute_error={audit.absolute_error:.6g}, "
            f"relative_error={audit.relative_error:.6g}, failed_zones={failed!r}."
        )


def zone_key(row: int, col: int) -> tuple[int, int]:
    return row // AUDIT_ZONE_CELLS, col // AUDIT_ZONE_CELLS


def _zone_result(
    key: tuple[int, int],
    allocated: float,
    reference: float,
    *,
    atol: float,
    rtol: float,
) -> ZoneAudit:
    absolute = abs(allocated - reference)
    relative = absolute / abs(reference) if reference != 0.0 else 0.0
    return ZoneAudit(
        zone=f"{key[0]}:{key[1]}",
        allocated=allocated,
        reference=reference,
        absolute_error=absolute,
        relative_error=relative,
        passed=absolute <= atol + rtol * abs(reference),
    )


def build_allocation_audit(
    *,
    allocation_path: str,
    rows_cols: list[tuple[int, int]],
    allocations: list[Any],
    analysis_overlaps: list[float],
    zone_references: dict[tuple[int, int], float] | None = None,
) -> AllocationAudit:
    """Compare valid source contributions over global and deterministic zones."""
    if not (
        len(rows_cols) == len(allocations) == len(analysis_overlaps)
    ):  # pragma: no cover - caller invariant
        raise ValueError("allocation audit inputs must be positionally aligned")
    allocated_by_zone: dict[tuple[int, int], list[float]] = {}
    reference_by_zone: dict[tuple[int, int], list[float]] = {}
    for (row, col), allocation in zip(rows_cols, allocations, strict=True):
        key = zone_key(row, col)
        allocated_by_zone.setdefault(key, []).append(float(allocation.valid_value))
        if zone_references is None:
            if allocation.reference_value is None:
                if float(allocation.valid_value) == 0.0:
                    reference_by_zone.setdefault(key, []).append(0.0)
                    continue
                raise ValueError("aligned audit requires per-cell reference values")
            reference_by_zone.setdefault(key, []).append(
                float(allocation.reference_value)
            )
    atol, rtol = (
        (ALIGNED_ATOL, ALIGNED_RTOL)
        if allocation_path == "aligned_block_sum"
        else (OFF_FRAME_ATOL, OFF_FRAME_RTOL)
    )
    allocated_totals = {
        key: math.fsum(values) for key, values in allocated_by_zone.items()
    }
    references = (
        {key: math.fsum(values) for key, values in reference_by_zone.items()}
        if zone_references is None
        else dict(zone_references)
    )
    if set(allocated_totals) != set(references):
        raise ValueError(
            "allocation audit zone membership differs between allocation and reference"
        )
    zones = tuple(
        _zone_result(key, allocated_totals[key], references[key], atol=atol, rtol=rtol)
        for key in sorted(references)
    )
    allocated_total = math.fsum(zone.allocated for zone in zones)
    reference_total = math.fsum(zone.reference for zone in zones)
    absolute = abs(allocated_total - reference_total)
    relative = absolute / abs(reference_total) if reference_total != 0.0 else 0.0
    global_pass = absolute <= atol + rtol * abs(reference_total)
    return AllocationAudit(
        allocation_path=allocation_path,
        candidate_cells=len(allocations),
        participating_cells=sum(value > 0.0 for value in analysis_overlaps),
        allocated_total=allocated_total,
        reference_total=reference_total,
        absolute_error=absolute,
        relative_error=relative,
        atol=atol,
        rtol=rtol,
        zones=zones,
        passed=global_pass and all(zone.passed for zone in zones),
    )


__all__ = [
    "AUDIT_ZONE_CELLS",
    "AllocationAudit",
    "AllocationConservationError",
    "build_allocation_audit",
    "zone_key",
]
