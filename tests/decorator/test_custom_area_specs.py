"""Tier 1 — what the custom-area grain declares (ADR 0020)."""

from __future__ import annotations

import pytest

import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins._rollups import ROLLUPS
from ghsci.indicators.builtins.custom_areas import (
    AREA_COPY_SLUGS,
    AREA_MAPS,
    AREA_TWINS,
    area_slug,
)
from ghsci.indicators.idl import IndicatorResultInput

pytestmark = pytest.mark.decorator

# Read at import: this tier's fixture empties the registry around every test.
SPECS = {spec.slug: spec for spec in indicator_registry.all_specs()}
AREA_SPECS = [spec for spec in SPECS.values() if spec.result_grain == "custom_area"]


def test_the_grain_has_its_56_indicators_under_one_prefix() -> None:
    assert len(AREA_SPECS) == 56
    assert all(spec.slug.startswith("area_") for spec in AREA_SPECS)


def test_every_weighted_region_rollup_has_a_twin_with_its_unit_and_topic() -> None:
    weighted = [
        rollup
        for rollup in ROLLUPS
        if rollup.to_grain == "region" and rollup.weighting == "population"
    ]
    assert len(weighted) == 40
    for rollup in weighted:
        twin = SPECS[area_slug(rollup.slug)]
        assert twin.unit == rollup.unit
        assert twin.category == rollup.category
        assert twin.valid_min == rollup.valid_min
        assert twin.valid_max == rollup.valid_max
        assert twin.inputs["value"].dependency_indicator_slug == rollup.base_slug


def test_twins_are_exactly_the_per_person_and_per_km2_figures() -> None:
    """The figures a map may colour by: anything summed would paint polygon size."""
    weighted = {
        spec.slug for spec in AREA_SPECS if spec.aggregation_method == "weighted_mean"
    }
    # The three ``area_pop_z_*`` walkability z-scores and the walkability index are
    # weighted means with no region twin (ADR 0021), so they are not twins a map
    # compares to the city.
    z_scores = {slug for slug in weighted if slug.startswith("area_pop_z_")}
    assert len(z_scores) == 3
    no_twin = z_scores | {"area_pop_all_cities_walkability"}
    assert set(AREA_TWINS) == weighted - no_twin
    assert len(AREA_TWINS) == 43
    for region_slug in AREA_TWINS.values():
        assert SPECS[region_slug].result_grain == "region"


def test_nothing_groups_by_the_grain() -> None:
    """Nothing can: a cell has several areas and containment one parent."""
    for spec in AREA_SPECS:
        assert not any(inp.grouped_by for inp in spec.inputs.values())


def test_no_area_figure_is_published_in_the_portal_catalog() -> None:
    assert not any(spec.publication for spec in AREA_SPECS)


def test_the_sample_point_means_read_their_base_by_value() -> None:
    value = SPECS["area_local_walkability"].inputs["value"]
    assert isinstance(value, IndicatorResultInput)
    assert value.dependency_indicator_slug == "sp_walkability_index"
    assert value.projection == "values"


def test_each_mapped_figure_reads_its_twins_copy_else_its_maps() -> None:
    """The report's map → area figure pairing lives beside ``AREA_TWINS``: a mapped
    figure reads its region twin's catalog copy, else the grid indicator its map
    shows, and the figures the Areas panel may offer are exactly these."""
    from ghsci.reports.build import AREA_MAPS as REPORT_AREA_MAPS
    from ghsci.reports.build import MAPS

    assert REPORT_AREA_MAPS is AREA_MAPS
    for name, area in AREA_MAPS.items():
        assert AREA_COPY_SLUGS[area] == AREA_TWINS.get(area, MAPS[name])
    assert AREA_COPY_SLUGS.keys() == {*AREA_TWINS, *AREA_MAPS.values()}


def test_no_unweighted_district_access_share_exists() -> None:
    """Only the population-weighted share is published per area."""
    assert not [s for s in SPECS if s.startswith("area_pct_access_500m_")]
    assert [s for s in SPECS if s.startswith("area_pop_pct_access_500m_")]
