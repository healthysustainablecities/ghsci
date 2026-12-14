"""The heat vulnerability index rule by rule (ADR 0019)."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins import urban_heat as heat
from ghsci.indicators.idl import ObservationInput
from ghsci.indicators.metrics import published_metrics
from ghsci.loaders.builtins._heat_keys import LEGACY_RESULT_KEYS
from ghsci.orchestration.resolver import _resolve_schedulable_indicator_slugs
from ghsci.orchestration.resolver.apply_resolution import planned_loader_classes
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.unit

CTX = SimpleNamespace(methodology=SimpleNamespace(grid_cell_min_inside=0.1))
#: The index slugs and the legacy result each publishes.
LEGACY = {
    **{
        index.slug: LEGACY_RESULT_KEYS[k]
        for index, k in zip(heat.HEAT_SUB_INDICES, ("hei", "hsi", "aci"), strict=True)
    },
    heat.GUHVI_SLUG: LEGACY_RESULT_KEYS["guhvi"],
    heat.CLASS_SLUG: LEGACY_RESULT_KEYS["guhvi_class"],
}


def _result(batch: Any) -> dict[Any, float]:
    return dict(zip(batch.feature_ids, batch.values, strict=True))


def _observed(slug: str) -> list[str]:
    spec = indicator_registry.get_spec(slug)
    return [
        i.attribute_key for i in spec.inputs.values() if isinstance(i, ObservationInput)
    ]


def test_inputs_publish_the_loaders_cell_value() -> None:
    for spec in heat.HEAT_INPUTS:
        assert _observed(spec.slug) == [spec.key]
    batch = heat.urban_heat_land_surface_temp_c(CTX, {"value": {"a": 31.2}}, None)
    assert _result(batch) == {"a": 31.2}
    assert heat.HEAT_INPUTS[0].key == "lst_c"


def test_index_slugs_publish_legacy_results() -> None:
    for slug, key in LEGACY.items():
        assert _observed(slug) == [key], slug
    batch = heat.urban_heat_guhvi(CTX, {"value": {"a": 41.0}}, None)
    assert _result(batch) == {"a": 41.0}
    batch = heat.urban_heat_guhvi_class(CTX, {"value": {"a": 4.0}}, None)
    assert _result(batch) == {"a": 4.0}


def test_no_own_pixel_slugs() -> None:
    slugs = {s.slug for s in indicator_registry.all_specs()}
    assert not {f"{spec.slug}_cell" for spec in heat.HEAT_INPUTS} & slugs
    assert not [m for m in published_metrics() if m.key.endswith("_cell")]


def test_indicators_import_only_heat_keys() -> None:
    tree = ast.parse(Path(heat.__file__).read_text())
    loaders = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module
        and node.module.startswith("ghsci.loaders")
    }
    assert loaders == {"ghsci.loaders.builtins._heat_keys"}


def test_every_input_slug_has_a_map() -> None:
    assert len(heat.HEAT_INPUTS) == 10
    for spec in heat.HEAT_INPUTS:
        assert indicator_registry.get_spec(spec.slug).publication is not None


def test_a_raw_input_passes_its_observation_through() -> None:
    batch = heat.urban_heat_land_surface_temp_c(CTX, {"value": {"a": 39.5}}, None)
    assert _result(batch) == {"a": 39.5}


@pytest.fixture
def empty_backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as db:
        yield db.open_project_backend(ProjectId(uuid4()))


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
    assert len(_family(empty_backend)) == 33


def test_each_family_reaches_the_map_and_the_city_but_the_class() -> None:
    families = {m.key: m for m in published_metrics() if m.topic == "urban_heat"}
    assert len(families) == 17
    for key, family in families.items():
        grains = {g.grain for g in family.grains}
        assert grains == (
            {"grid_cell"} if key == heat.CLASS_SLUG else {"grid_cell", "region"}
        )
