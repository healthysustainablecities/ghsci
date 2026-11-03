"""Tier 2 — coverage-weighted population at the analysis-region boundary.

Population is an extensive quantity. A grid cell straddling the unbuffered analysis
region owes that region its *share* of the people, so::

    effective_population_weight = population_total x analysis_region_overlap_fraction
    regional_population         = SUM(effective_population_weight)

The rule this replaced admitted a cell at >= 10 % overlap and dropped it below, so a
cell 9.9 % inside contributed *nothing* while one 10.1 % inside contributed its
*entire* population. These tests pin the three things that made that rule wrong, and
that the new one must not reintroduce: conservation, continuity, and invalidation.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from shapely.geometry import MultiPolygon, box

from ghsci.indicators._input_fingerprint import compute_input_fingerprint
from ghsci.indicators._input_resolver import _ResolvedInput
from ghsci.indicators._weights import (
    ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
    effective_population_weight,
)
from ghsci.indicators.registry import indicator_registry
from ghsci.roi._geometry import AnalysisRegionOverlap

pytestmark = pytest.mark.unit


# ---- conservation ----------------------------------------------------


def test_allocated_regional_population_equals_sum_of_pop_times_fraction() -> None:
    """The conservation invariant, stated directly.

    Whatever the boundary geometry, the region's population is exactly the sum of each
    cell's population scaled by its own overlap — no cell is double-counted, none is
    dropped, and no people are invented at the edge."""
    region = AnalysisRegionOverlap(box(0.0, 0.0, 1.0, 1.0))
    # Cells laid across the eastern boundary: fully in, mostly in, half, sliver, out.
    cells = [
        (box(0.1, 0.1, 0.2, 0.2), 500.0),
        (box(0.9, 0.1, 1.05, 0.2), 250.0),
        (box(0.95, 0.3, 1.05, 0.4), 100.0),
        (box(0.99, 0.5, 1.09, 0.6), 800.0),
        (box(2.0, 2.0, 2.1, 2.1), 999.0),
    ]
    fractions = [region.fraction(geom) for geom, _ in cells]

    allocated = sum(
        effective_population_weight(
            pop, frac, feature_id=f"c{i}", context="conservation test"
        )
        for i, ((_geom, pop), frac) in enumerate(zip(cells, fractions, strict=True))
    )
    expected = sum(
        pop * frac for (_geom, pop), frac in zip(cells, fractions, strict=True)
    )

    assert allocated == pytest.approx(expected, rel=1e-12)
    # Sanity: the boundary cells really are partial, or this proves nothing.
    assert fractions[0] == pytest.approx(1.0)
    assert 0.0 < fractions[1] < 1.0
    assert 0.0 < fractions[3] < 0.2
    assert fractions[4] == 0.0
    # And the region never claims more people than exist inside it.
    assert allocated < sum(pop for _geom, pop in cells)


def test_overlap_is_continuous_as_the_boundary_sweeps_across_a_cell() -> None:
    """No discontinuity anywhere — least of all at 10 %.

    The old rule's defect was a step: the regional population jumped by a whole cell as
    the boundary crossed 10 % of it. Here the allocated population is a straight line in
    the boundary position, and crossing 10 % is unremarkable."""
    cell = box(1.0, 0.0, 2.0, 1.0)
    population = 1000.0

    def allocated(boundary_x: float) -> float:
        region = AnalysisRegionOverlap(box(0.0, 0.0, boundary_x, 1.0))
        return population * region.fraction(cell)

    # Straight across the old cliff: 9.9 % -> 10.1 % moves 2 people, not 1000.
    assert allocated(1.101) - allocated(1.099) == pytest.approx(2.0, abs=0.5)

    # And the whole sweep is monotone with small, even steps.
    xs = [1.0 + i / 20 for i in range(21)]
    values = [allocated(x) for x in xs]
    assert values == sorted(values)
    steps = [b - a for a, b in zip(values[:-1], values[1:], strict=True)]
    assert max(steps) - min(steps) < 1.0  # even, i.e. linear in the boundary


def test_multipolygon_region_overlap() -> None:
    """A region can be a MultiPolygon (an island city, a split urban centre), and a
    cell straddling one of its parts is weighted by that part."""
    region = AnalysisRegionOverlap(MultiPolygon([box(0, 0, 1, 1), box(3, 0, 4, 1)]))
    assert region.fraction(box(0.2, 0.2, 0.4, 0.4)) == pytest.approx(1.0)
    assert region.fraction(box(2.95, 0.2, 3.05, 0.3)) == pytest.approx(0.5, rel=1e-3)
    assert region.fraction(box(1.5, 0.2, 1.6, 0.3)) == 0.0  # in the gap


def test_cell_touching_the_boundary_edge_on_has_no_overlap() -> None:
    """A cell that shares only a boundary *line* with the region overlaps it in zero
    area — a line is not a sliver of a cell, and must not become one."""
    region = AnalysisRegionOverlap(box(0.0, 0.0, 1.0, 1.0))
    assert region.fraction(box(1.0, 0.2, 1.1, 0.3)) == 0.0


# ---- fingerprint: changing only the fraction must invalidate ----------


def _rollup_spec() -> Any:
    """A real shipped rollup — it declares the weight and the coverage multiplier."""
    return indicator_registry.get_spec("pop_walkability")


_RS_ID = UUID("11111111-1111-1111-1111-111111111111")
_REGION_ID = UUID("22222222-2222-2222-2222-222222222222")


def _fingerprint(multipliers: dict[Any, float | None]) -> str:
    """Fingerprint the rollup with a given set of coverage multipliers, holding every
    other input **fixed** — so any difference in the digest can only have come from the
    multipliers."""

    class _RS:
        id = _RS_ID
        input_fingerprint = "upstream-fp"

    resolved = {
        "cell_value": _ResolvedInput(
            data={_REGION_ID: 0.5},
            relationships=[],
            weight_observations=[],
            weight_multipliers=multipliers,
            upstream_result_set=_RS(),
            strategy="rollup_pushdown",
        )
    }
    return compute_input_fingerprint(_rollup_spec(), {}, resolved, None)


def test_changing_only_the_overlap_fraction_invalidates_the_result() -> None:
    """This is the whole reason the multipliers ride on the owning input's sidecar.

    The multiplier alias is consumed by the aggregation and skipped during resolution,
    so it never reaches ``resolved_inputs`` on its own and contributes nothing to the
    fingerprint by default. Without the sidecar, re-deriving the overlap fractions — a
    boundary correction, or a fix to the fraction itself — would leave every
    population-weighted regional result frozen at its old value."""
    cell = uuid4()
    before = _fingerprint({cell: 1.0})
    after = _fingerprint({cell: 0.5})
    assert before != after


def test_fingerprint_is_stable_when_nothing_changed() -> None:
    cell = uuid4()
    assert _fingerprint({cell: 0.42}) == _fingerprint({cell: 0.42})


def test_fingerprint_survives_a_missing_multiplier() -> None:
    """A missing attribute resolves to None (deliberately kept distinct from 0.0), so
    the fingerprint must serialize None rather than crash trying to float() it. The
    aggregation is what rejects the missing value — the fingerprint's job is only to
    notice it changed."""
    cell = uuid4()
    missing = _fingerprint({cell: None})
    present = _fingerprint({cell: 1.0})
    assert missing != present


# ---- the loader's fraction feeds the weight, end to end ---------------


def test_effective_weight_is_the_product_of_the_two_stored_facts() -> None:
    """``population_total`` and ``analysis_region_overlap_fraction`` are stored
    separately, on purpose, and multiplied at compute time.

    Materialising the product at ingest would go stale the instant a scenario overrode
    the population or swapped the cell, and would quietly oblige scenario authors to
    maintain a second derived observation by hand."""
    assert ANALYSIS_REGION_OVERLAP_ATTRIBUTE == "analysis_region_overlap_fraction"
    assert effective_population_weight(
        400.0, 0.25, feature_id="c", context="t"
    ) == pytest.approx(100.0)
    assert effective_population_weight(
        400.0, 1.0, feature_id="c", context="t"
    ) == pytest.approx(400.0)
    assert effective_population_weight(
        400.0, 0.0, feature_id="c", context="t"
    ) == pytest.approx(0.0)


# ---- pop_per_sqkm's own fingerprint (the grouped-attribute path) -------


def _pop_per_sqkm_fingerprint(
    grouped_overlap: dict[Any, dict[Any, float | None]],
) -> str:
    """Fingerprint pop_per_sqkm's population with a given grouped coverage set,
    everything else held fixed — so any digest difference can only have come from
    the fractions. ``pop_per_sqkm`` is the ratio of the stored ``region_population``
    and ``region_area_sqkm`` (``city_profile.RATIOS``): the coverage set is
    ``region_population``'s input, and its result's fingerprint carries it on."""
    spec = indicator_registry.get_spec("region_population")
    resolved = {
        "cell_overlap": _ResolvedInput(
            data=grouped_overlap, relationships=[], strategy="feature_attribute_grouped"
        ),
    }
    return compute_input_fingerprint(spec, {}, resolved, None)


def test_pop_per_sqkm_fingerprint_moves_when_only_a_fraction_changes() -> None:
    """The grouped-attribute shape must reach the fingerprint.

    It very nearly did not. The fingerprint used to pick its branch by *shape*: the
    numeric-values branch admits a dict only when every value is a number, so a grouped
    attribute (``dict[parent, dict[child, value]]``) fell through to the row path, which
    yields nothing for a dict-of-dicts. The coverage fractions would have contributed
    **silently nothing**, and re-deriving them — a boundary correction, a fix to the
    fraction itself — would have left pop_per_sqkm frozen at its old value. Dispatching
    on the declared input type is what closes it."""
    region, cell = _REGION_ID, uuid4()
    before = _pop_per_sqkm_fingerprint({region: {cell: 1.0}})
    after = _pop_per_sqkm_fingerprint({region: {cell: 0.5}})
    assert before != after


def test_pop_per_sqkm_fingerprint_distinguishes_missing_from_zero() -> None:
    """``None`` (no fraction recorded) and ``0.0`` (a cell genuinely outside) mean
    opposite things, and the fingerprint must not collapse them."""
    region, cell = _REGION_ID, uuid4()
    missing = _pop_per_sqkm_fingerprint({region: {cell: None}})
    zero = _pop_per_sqkm_fingerprint({region: {cell: 0.0}})
    assert missing != zero


def test_pop_per_sqkm_fingerprint_is_stable_when_nothing_changed() -> None:
    region, cell = _REGION_ID, uuid4()
    grouped: dict[Any, dict[Any, float | None]] = {region: {cell: 0.42}}
    assert _pop_per_sqkm_fingerprint(grouped) == _pop_per_sqkm_fingerprint(grouped)
