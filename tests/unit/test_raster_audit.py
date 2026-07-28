from __future__ import annotations

from types import SimpleNamespace

import pytest

from ghsci.loaders.builtins._raster_audit import build_allocation_audit

pytestmark = pytest.mark.unit


def _allocation(value: float, reference: float):
    return SimpleNamespace(valid_value=value, reference_value=reference)


def test_aligned_audit_passes_matching_global_and_zone_totals() -> None:
    audit = build_allocation_audit(
        allocation_path="aligned_block_sum",
        rows_cols=[(0, 0), (0, 1)],
        allocations=[_allocation(1.0, 1.0), _allocation(2.0, 2.0)],
        analysis_overlaps=[1.0, 1.0],
    )
    assert audit.passed
    assert audit.allocated_total == audit.reference_total == 3.0


def test_zone_audit_catches_locally_swapped_mass_even_if_global_total_matches() -> None:
    audit = build_allocation_audit(
        allocation_path="off_frame_coverage_fraction",
        rows_cols=[(0, 0), (0, 100)],
        allocations=[_allocation(0.0, 0.0), _allocation(10.0, 0.0)],
        analysis_overlaps=[1.0, 1.0],
        zone_references={(0, 0): 10.0, (0, 1): 0.0},
    )
    assert audit.allocated_total == audit.reference_total
    assert not audit.passed
    assert sum(not zone.passed for zone in audit.zones) == 2
