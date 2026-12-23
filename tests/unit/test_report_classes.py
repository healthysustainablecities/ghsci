"""Tier 2 — the report's colour classes are the web maps' (ADR 0032)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from ghsci.distributions import percentile_sample
from ghsci.indicators.builtins.custom_areas import AREA_COPY_SLUGS, AREA_MAPS
from ghsci.indicators.registry import indicator_registry
from ghsci.reports import classes
from ghsci.reports import figures as F
from ghsci.reports.build import MAPS

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_CASES = json.loads((_ROOT / "tests/fixtures/class_breaks.json").read_text())


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case["name"])
def test_the_breaks_are_the_web_apps(case: dict[str, Any]) -> None:
    """``classification.test.ts`` holds the web app to the same file."""
    assert classes.quantile_breaks(case["values"]) == pytest.approx(case["quantile"])
    assert classes.equal_breaks(case["values"]) == pytest.approx(case["equal"])


def test_cells_are_classed_by_the_percentiles_their_tiles_are_published_with() -> None:
    values = np.random.default_rng(1).lognormal(8, 1, 5000)
    sample = percentile_sample(values.astype(np.float32))
    assert classes.cell_breaks(values.tolist()) == [sample[k] for k in (20, 40, 60, 80)]


def test_a_value_at_a_break_is_in_the_class_above_as_the_map_paints_it() -> None:
    breaks = [0.1, 0.2]
    assert [classes.class_of(v, breaks) for v in (0.05, 0.1, 0.15, 0.2)] == [0, 1, 1, 2]
    assert classes.class_of(float(np.float32(0.1)), breaks) == 1


def test_fewer_classes_keep_both_ends_of_the_scale() -> None:
    five = classes.class_colours("heat", 5)
    assert classes.class_colours("heat", 1) == [five[4]]
    assert classes.class_colours("heat", 2) == [five[0], five[4]]
    assert classes.class_colours("heat", 3) == [five[0], five[2], five[4]]
    assert classes.class_colours("heat", 4) == [five[0], five[1], five[3], five[4]]


def test_a_share_has_fixed_classes_on_analysis_too() -> None:
    """Analysis rules a map by its unit (``fixedScales.ts``): the unit of every map
    printed on 0-100 % must be one it gives those classes."""
    source = (_ROOT / "svelte/src/lib/choropleth/fixedScales.ts").read_text()
    ruled = set(re.findall(r"^\t(\w+): \{ domain: \[0, 100\]", source, re.M))
    units = {spec.slug: spec.unit for spec in indicator_registry.all_specs()}
    for name, slug in MAPS.items():
        for by_areas, drawn in (
            (False, slug),
            (True, AREA_COPY_SLUGS[AREA_MAPS[name]]),
        ):
            unit = units[drawn]
            assert (unit in ruled) == F.map_kind(name, by_areas).percent, drawn
