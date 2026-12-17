"""Tier 2 — the plain (unweighted) regional mean of the four ``local_*`` grid indicators (S4.2).

Legacy GHSCI's city table holds, beside the population-weighted ``pop_*`` figures, the plain
mean of its grid columns (``extra_unweighted_vars`` -> ``gdf_grid[...].mean()``) under the
grid's own names. ghsci slugs are unique across grains, so they are ``mean_*`` where the
weighted ones are ``pop_*``. They are a different quantity from the weighted ones, so each is a
metric family of its own rather than a second region member of the weighted family.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from ghsci.indicators import builtins  # noqa: F401  (side-effect: registers builtins)
from ghsci.indicators._metric_labels import BASIS_NOTES
from ghsci.indicators.builtins._rollups import ROLLUPS, _build
from ghsci.indicators.metrics import _basis, published_metrics
from ghsci.indicators.registry import indicator_registry

pytestmark = pytest.mark.unit

#: unweighted slug -> (grid base, population-weighted twin)
PAIRS = {
    "mean_nh_pop_density": ("local_nh_population_density", "pop_nh_pop_density"),
    "mean_nh_intersection_density": (
        "local_nh_intersection_density",
        "pop_nh_intersection_density",
    ),
    "mean_daily_living": ("local_daily_living", "pop_daily_living"),
    "mean_walkability": ("local_walkability", "pop_walkability"),
}


def _spec(slug: str):
    return indicator_registry.get_spec(slug)


def test_the_kernel_re_emits_the_delivered_mean() -> None:
    region = uuid4()
    _kwargs, kernel = _build(next(r for r in ROLLUPS if r.slug == "mean_daily_living"))
    (row,) = kernel(SimpleNamespace(), {"cell_value": {region: 1.25}}, None)
    assert (row.feature_id, row.value) == (region, 1.25)


def test_a_plain_mean_over_the_cities_squares_is_worded_as_one() -> None:
    assert _basis(_spec("mean_walkability")) == "per_square"
    assert _basis(_spec("pop_walkability")) == "per_person"
    assert _basis(_spec("local_walkability")) == "per_cell"
    assert _basis(_spec("region_area_sqkm")) == "direct"
    assert set(BASIS_NOTES) == {
        "per_person",
        "per_square",
        "per_cell",
        "per_km_square",
        "direct",
    }


def test_they_are_published_with_their_own_copy_and_a_whole_city_figure_only() -> None:
    published = {m.key: m for m in published_metrics()}
    for slug in PAIRS:
        metric = published[slug]
        assert [g.grain for g in metric.grains] == ["region"]
        assert metric.grains[0].basis_note == BASIS_NOTES["per_square"]
        # the weighted metric's label must tell the two apart in the picker
        twin = next(
            m
            for m in published.values()
            if PAIRS[slug][1] in {g.slug for g in m.grains}
        )
        assert metric.label != twin.label
