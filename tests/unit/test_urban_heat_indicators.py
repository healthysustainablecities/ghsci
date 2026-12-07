"""The heat vulnerability index rule by rule (ADR 0019)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest

import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins import urban_heat as heat
from ghsci.indicators.builtins._params import HeatIndexParams
from ghsci.indicators.config import indicator_params_by_slug
from ghsci.indicators.idl import IndicatorResultInput, ObservationInput
from ghsci.indicators.metrics import published_metrics
from ghsci.loaders.builtins.urban_heat import OWN_PIXELS
from ghsci.orchestration.resolver import _resolve_schedulable_indicator_slugs
from ghsci.orchestration.resolver.apply_resolution import planned_loader_classes
from ghsci.settings.urban_heat import UrbanHeatConfig
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.unit

CTX = SimpleNamespace(methodology=SimpleNamespace(grid_cell_min_inside=0.1))
DEFAULTS = HeatIndexParams()
LST, ALBEDO = heat.HEAT_INPUTS[0], heat.HEAT_INPUTS[1]
SENSITIVITY_KEYS = [s.key for s in heat.HEAT_INPUTS if s.pillar == "sensitivity"]
ADAPTIVE_KEYS = [s.key for s in heat.HEAT_INPUTS if s.pillar == "adaptive_capability"]


def _result(batch: Any) -> dict[Any, float]:
    return dict(zip(batch.feature_ids, batch.values, strict=True))


def _exposure(
    lst: dict[str, float],
    valid: dict[str, float],
    inside: dict[str, float | None] | None = None,
    params: HeatIndexParams = DEFAULTS,
    ctx: Any = CTX,
) -> dict[Any, float]:
    inputs = {
        "lst_c": lst,
        "heat_land_share": valid,
        "inside": inside or dict.fromkeys(lst, 1.0),
    }
    return _result(heat.urban_heat_exposure_index(ctx, inputs, params))


def test_scores_run_from_0_to_100_and_a_reversed_input_runs_the_other_way() -> None:
    values = np.array([10.0, 15.0, 20.0])
    assert list(heat.heat_scores(LST, values, (10.0, 20.0))) == [0, 50, 100]
    assert list(heat.heat_scores(ALBEDO, values, (10.0, 20.0))) == [100, 50, 0]


def test_a_value_beyond_the_range_is_clamped() -> None:
    scores = heat.heat_scores(LST, np.array([5.0, 25.0]), (10.0, 20.0))
    assert list(scores) == [0, 100]


def test_a_mostly_invalid_square_does_not_set_the_range_but_still_scores() -> None:
    scores = _exposure(
        {"sliver": 24.0, "cool": 35.0, "hot": 45.0},
        {"sliver": 0.04, "cool": 0.9, "hot": 0.9},
    )
    assert scores == {"sliver": 0.0, "cool": 0.0, "hot": 100.0}


def test_with_no_minimum_the_sliver_sets_the_range() -> None:
    scores = _exposure(
        {"sliver": 25.0, "cool": 35.0, "hot": 45.0},
        {"sliver": 0.04, "cool": 0.9, "hot": 0.9},
        params=HeatIndexParams(heat_min_land_share=0.0),
    )
    assert scores == {"sliver": 0.0, "cool": 50.0, "hot": 100.0}


def test_only_cells_inside_the_region_set_the_range() -> None:
    scores = _exposure(
        {"buffer": 60.0, "cool": 30.0, "hot": 40.0},
        dict.fromkeys(("buffer", "cool", "hot"), 1.0),
        inside={"buffer": 0.05, "cool": 1.0, "hot": 1.0},
    )
    assert scores == {"buffer": 100.0, "cool": 0.0, "hot": 100.0}


def test_a_methodology_with_no_minimum_takes_any_share_of_a_cell() -> None:
    ctx = SimpleNamespace(methodology=SimpleNamespace(grid_cell_min_inside=None))
    scores = _exposure(
        {"edge": 20.0, "out": 10.0, "hot": 40.0},
        dict.fromkeys(("edge", "out", "hot"), 1.0),
        inside={"edge": 0.05, "out": 0.0, "hot": 1.0},
        ctx=ctx,
    )
    assert scores == {"edge": 0.0, "out": 0.0, "hot": 100.0}


def test_robust_scoring_clamps_the_extremes() -> None:
    lst = {str(i): float(i) for i in range(101)}
    scores = _exposure(
        lst,
        dict.fromkeys(lst, 1.0),
        params=HeatIndexParams(heat_normalisation="robust"),
    )
    assert scores["0"] == scores["5"] == 0.0
    assert scores["50"] == pytest.approx(50.0)
    assert scores["95"] == scores["100"] == 100.0


def test_an_input_with_one_value_cannot_score() -> None:
    assert _exposure({"a": 30.0, "b": 30.0}, {"a": 1.0, "b": 1.0}) == {}


def test_sensitivity_is_the_mean_of_its_inputs_and_nobody_scores_zero() -> None:
    cells = ("a", "b")
    inputs: dict[str, Any] = {key: {"a": 0.0, "b": 1.0} for key in SENSITIVITY_KEYS}
    inputs["popv_pct"] = {"a": None, "b": 20.0}
    inputs["heat_land_share"] = dict.fromkeys(cells, 1.0)
    inputs["inside"] = dict.fromkeys(cells, 1.0)
    scores = _result(heat.urban_heat_sensitivity_index(CTX, inputs, DEFAULTS))
    # albedo and NDVI reverse. "a" scores 100 on those two and 0 on the other four;
    # "b" the other way round, with its vulnerable share alone setting that input's range
    assert scores["a"] == pytest.approx(200 / 6)
    assert scores["b"] == pytest.approx(300 / 5)


def test_adaptive_capability_reads_its_inputs_on_a_fixed_range() -> None:
    inputs: dict[str, Any] = {
        "cdr": {"a": 150.0, "b": None},
        "shdi": {"a": 30.0, "b": 30.0},
        "imr": {"a": 60.0, "b": 60.0},
    }
    assert set(inputs) == set(ADAPTIVE_KEYS)
    scores = _result(heat.urban_heat_adaptive_capability_index(CTX, inputs, None))
    assert scores["a"] == pytest.approx((100 + 30 + 60) / 3)
    assert scores["b"] == pytest.approx((0 + 30 + 60) / 3)


def test_the_index_needs_all_three_sub_indices() -> None:
    inputs = {
        "exposure": {"a": 30.0, "b": 10.0},
        "sensitivity": {"a": 60.0, "b": 10.0},
        "adaptive_capability": {"a": 90.0},
    }
    assert _result(heat.urban_heat_guhvi(CTX, inputs, None)) == {"a": 60.0}


def test_classes_are_exact_quintiles_of_the_cells_inside() -> None:
    values = np.arange(100, dtype=float)
    reference = np.ones(100, bool)
    classes, cuts = heat.heat_classes(values, reference)
    assert list(np.bincount(classes)[1:]) == [20, 20, 20, 20, 20]
    assert classes[0] == 1 and classes[-1] == 5
    assert list(cuts) == pytest.approx([19.8, 39.6, 59.4, 79.2])


def test_a_value_on_a_cut_off_takes_the_lower_class() -> None:
    values = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    classes, cuts = heat.heat_classes(values, np.ones(6, bool))
    on_cut = heat.heat_classes(np.append(values, cuts[3]), np.append(np.ones(6), 0) > 0)
    assert on_cut[0][-1] == 4 and classes[-1] == 5


def test_a_cell_outside_takes_a_class_but_sets_no_cut_off() -> None:
    inputs = {
        "index": {str(i): float(i) for i in range(10)} | {"buffer": 1000.0},
        "inside": dict.fromkeys(map(str, range(10)), 1.0) | {"buffer": 0.01},
    }
    batch = heat.urban_heat_guhvi_class(CTX, inputs, None)
    assert batch.lineage_json["quintile_cut_offs"] == pytest.approx(
        [1.8, 3.6, 5.4, 7.2]
    )
    assert _result(batch)["buffer"] == 5.0


def test_the_most_vulnerable_class_is_100() -> None:
    inputs = {"class": {"a": 5.0, "b": 4.0}}
    batch = heat.pct_urban_heat_guhvi_class_5_most_vulnerable(CTX, inputs, None)
    assert _result(batch) == {"a": 100.0, "b": 0.0}


def test_a_cell_with_an_index_counts_100_and_one_without_counts_0() -> None:
    inputs = {"index": {"a": 41.0}, "inside": {"a": 1.0, "b": 1.0, "c": None}}
    batch = heat.pct_urban_heat_guhvi_measured(CTX, inputs, None)
    assert _result(batch) == {"a": 100.0, "b": 0.0, "c": 0.0}


def test_the_share_of_people_with_an_index_reaches_the_city() -> None:
    spec = indicator_registry.get_spec("pop_pct_urban_heat_guhvi_measured")
    assert (spec.result_grain, spec.unit) == ("region", "percent_0_100")
    assert spec.name == "Share of people with a heat index"


def test_a_raw_input_passes_its_observation_through() -> None:
    batch = heat.urban_heat_land_surface_temp_c(CTX, {"value": {"a": 39.5}}, None)
    assert _result(batch) == {"a": 39.5}


def test_the_settings_reach_the_scored_indices_only() -> None:
    config = make_project_config().model_copy(
        update={
            "urban_heat": UrbanHeatConfig(normalisation="robust", min_land_share=0.25)
        }
    )
    slugs = [i.slug for i in heat.HEAT_SUB_INDICES]
    params = indicator_params_by_slug(config, slugs)
    expected = {"heat_normalisation": "robust", "heat_min_land_share": 0.25}
    assert params == {
        "urban_heat_exposure_index": expected,
        "urban_heat_sensitivity_index": expected,
    }


@pytest.fixture
def empty_backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as db:
        yield db.open_project_backend(ProjectId(uuid4()))


def test_only_the_input_maps_read_what_a_cell_saw_itself() -> None:
    """The index, its scores and every city figure stay on the squares of the method:
    a cell's own pixels reach four maps and nothing built on them."""
    own = {spec.own_slug for spec in heat.HEAT_INPUTS if spec.own_pixels}
    assert len(own) == 4
    for spec in indicator_registry.all_specs():
        inputs = spec.inputs.values()
        reads_own = any(
            isinstance(i, ObservationInput) and i.attribute_key.endswith(OWN_PIXELS)
            for i in inputs
        )
        assert reads_own == (spec.slug in own), spec.slug
        assert not own & {
            i.dependency_indicator_slug
            for i in inputs
            if isinstance(i, IndicatorResultInput)
        }, spec.slug


def _family(backend: Any) -> set[str]:
    slugs = _resolve_schedulable_indicator_slugs(
        loader_classes=planned_loader_classes(make_project_config()),
        project_backend=backend,
        params_by_role={"raster_grid": {"attribute_key": "population_total"}},
    )
    return {
        slug
        for slug in slugs
        if indicator_registry.get_spec(slug).category == "urban_heat"
    }


def test_the_family_is_scheduled_for_every_project(empty_backend: Any) -> None:
    assert len(_family(empty_backend)) == 37


def test_each_family_reaches_the_map_and_the_city_but_the_class() -> None:
    families = {m.key: m for m in published_metrics() if m.topic == "urban_heat"}
    assert len(families) == 17
    for key, family in families.items():
        grains = {g.grain for g in family.grains}
        assert grains == (
            {"grid_cell"} if key == heat.CLASS_SLUG else {"grid_cell", "region"}
        )
