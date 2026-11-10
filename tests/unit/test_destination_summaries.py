"""Tier 2 — the destination summaries legacy GHSCI keeps (``_08_destination_summary``).

Legacy counts each destination category per grid cell (``population_dest_summary``,
``ST_Intersects(cell, destination)``) and inside the study region
(``urban_dest_summary``), with the region's count per km² and per km² per 10,000
residents. These tests pin the four generated indicators per category on hand-built
extracts.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import shapely
import yaml
from shapely.geometry import box

import ghsci.indicators.builtins.city_profile as city_profile
import ghsci.indicators.builtins.destinations as destinations
from ghsci.indicators import indicator_registry
from ghsci.indicators._result_writer import batch_rows
from ghsci.indicators.builtins.destinations import COUNTED, DESTINATIONS
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.storage.interfaces.feature import PointFeatures

pytestmark = pytest.mark.unit

_WHO_YAML = (
    Path(destinations.__file__).resolve().parents[2]
    / "loaders"
    / "data"
    / "who_destinations.yaml"
)
_CTX = SimpleNamespace(
    methodology=resolve_methodology("legacy_v0"), shared_artifacts=None
)


def _kernel(slug: str) -> Any:
    return getattr(city_profile, slug)


def _network(crs: str = "EPSG:4326") -> list[Any]:
    return [SimpleNamespace(type_slug="network", attributes_json={"target_crs": crs})]


def _cell(geometry: Any) -> Any:
    return SimpleNamespace(
        id=uuid4(),
        type_slug="grid_cell",
        geometry_wkb_hex=shapely.to_wkb(geometry, hex=True),
        attributes_json={},
    )


def _pois(*points: tuple[float, float, str]) -> PointFeatures:
    return PointFeatures(
        ids=[uuid4() for _ in points],
        ingestion_run_ids=[uuid4() for _ in points],
        x=np.array([p[0] for p in points], dtype=float),
        y=np.array([p[1] for p in points], dtype=float),
        attributes={"category_id": [p[2] for p in points]},
    )


def _region(geometry: Any, ref: str = REGION_SOURCE_RECORD_REF) -> Any:
    return SimpleNamespace(
        id=uuid4(),
        source_record_ref=ref,
        geometry_wkb_hex=shapely.to_wkb(geometry, hex=True),
    )


def test_every_bundled_category_has_exactly_one_row() -> None:
    """A category the POI loader classifies but no row describes would be ingested and
    never counted; a row for a category it no longer has would count nothing."""
    bundled = [c["id"] for c in yaml.safe_load(_WHO_YAML.read_text())["categories"]]
    assert sorted(d.criterion for d in COUNTED) == sorted(bundled)
    assert len({d.key for d in DESTINATIONS}) == len(DESTINATIONS)


def test_each_category_registers_its_four_indicators() -> None:
    specs = {s.slug: s for s in indicator_registry.all_specs()}
    for dest in COUNTED:
        grid = specs[f"grid_dest_count_{dest.key}"]
        count = specs[f"dest_count_{dest.key}"]
        per_sqkm = specs[f"dest_per_sqkm_{dest.key}"]
        per_pop = specs[f"dest_per_sqkm_per_10kpop_{dest.key}"]
        assert (grid.result_grain, grid.computation_kind) == ("grid_cell", "direct")
        assert grid.metric_family == count.slug  # one metric: map grid + city figure
        assert (count.result_grain, count.computation_kind) == ("region", "direct")
        assert {per_sqkm.result_grain, per_pop.result_grain} == {"region"}
        assert per_sqkm.inputs["area"].dependency_indicator_slug == "region_area_sqkm"
        assert per_pop.inputs["population"].dependency_indicator_slug == (
            "region_population"
        )


def test_the_taxonomy_pt_any_is_counted_under_the_osm_stop_key() -> None:
    """``pt_any`` means best-of-GTFS-and-OSM in the access slugs; these are OSM stops."""
    slugs = {s.slug for s in indicator_registry.all_specs()}
    assert "dest_count_pt_osm_any" in slugs
    assert "dest_count_pt_any" not in slugs


def test_a_cell_counts_its_destinations_edge_inclusive_and_an_empty_cell_holds_zero() -> (
    None
):
    a, b, empty = _cell(box(0, 0, 1, 1)), _cell(box(1, 0, 2, 1)), _cell(box(2, 0, 3, 1))
    pois = _pois(
        (0.5, 0.5, "restaurant"),
        (0.2, 0.7, "restaurant"),
        (1.0, 0.5, "restaurant"),  # on the edge A shares with B: in exactly one
        (1.5, 0.5, "cafe"),
        (9.0, 9.0, "restaurant"),  # in no cell
    )
    inputs = {"grid_cells": [a, b, empty], "network": _network(), "destinations": pois}

    def counts(slug: str) -> dict[Any, int]:
        batch = _kernel(slug)(_CTX, inputs, None)
        return dict(zip(batch.feature_ids, batch.values, strict=True))

    restaurants = counts("grid_dest_count_restaurant")
    assert restaurants[empty.id] == 0
    # The edge point is drawn into A or B, never both: A holds 2 or 3, B the rest.
    assert (restaurants[a.id], restaurants[b.id]) in {(2, 1), (3, 0)}
    assert counts("grid_dest_count_cafe") == {a.id: 0, b.id: 1, empty.id: 0}
    assert counts("grid_dest_count_bar") == {a.id: 0, b.id: 0, empty.id: 0}


def test_counts_run_in_the_networks_metric_crs() -> None:
    cell = _cell(box(10.0, 45.0, 10.01, 45.01))
    inputs = {
        "grid_cells": [cell],
        "network": _network("EPSG:32632"),
        "destinations": _pois((10.005, 45.005, "pub"), (10.02, 45.005, "pub")),
    }
    batch = _kernel("grid_dest_count_pub")(_CTX, inputs, None)
    assert list(batch.values) == [1]


def test_without_a_network_or_cells_there_is_nothing_to_count() -> None:
    pois = _pois((0.5, 0.5, "pub"))
    kernel = _kernel("grid_dest_count_pub")
    no_net = {
        "grid_cells": [_cell(box(0, 0, 1, 1))],
        "network": [],
        "destinations": pois,
    }
    no_cells = {"grid_cells": [], "network": _network(), "destinations": pois}
    assert list(kernel(_CTX, no_net, None).feature_ids) == []
    assert list(kernel(_CTX, no_cells, None).feature_ids) == []


def test_the_region_counts_inside_the_unbuffered_region_boundary_included() -> None:
    region = _region(box(0, 0, 2, 2))
    buffered = _region(box(-5, -5, 7, 7), ref="acquisition_region")
    pois = _pois(
        (1.0, 1.0, "bar"),
        (2.0, 1.0, "bar"),  # on the boundary
        (3.0, 1.0, "bar"),  # in the buffer only
        (1.5, 1.5, "cafe"),
    )
    inputs = {"region": [buffered, region], "network": _network(), "destinations": pois}

    (row,) = _kernel("dest_count_bar")(_CTX, inputs, None)
    assert (row.feature_id, row.value) == (region.id, 2)
    # A category with no destination is a count of 0, not a missing figure.
    (none,) = _kernel("dest_count_food_court")(_CTX, inputs, None)
    assert none.value == 0
    assert (
        list(_kernel("dest_count_bar")(_CTX, {**inputs, "region": [buffered]}, None))
        == []
    )


def test_the_densities_divide_by_the_citys_own_area_and_population() -> None:
    r, other = uuid4(), uuid4()
    (per_sqkm,) = batch_rows(
        _kernel("dest_per_sqkm_cafe")(
            _CTX, {"count": {r: 30, other: 4}, "area": {r: 12.0}}, None
        )
    )
    assert (per_sqkm.feature_id, per_sqkm.value) == (r, 2.5)

    (per_pop,) = batch_rows(
        _kernel("dest_per_sqkm_per_10kpop_cafe")(
            _CTX, {"per_sqkm": {r: 2.5}, "population": {r: 50_000.0}}, None
        )
    )
    assert per_pop.value == pytest.approx(0.5)  # legacy: count / area / (pop / 10000)

    assert (
        batch_rows(
            _kernel("dest_per_sqkm_cafe")(
                _CTX, {"count": {r: 3}, "area": {r: 0.0}}, None
            )
        )
        == []
    )
    assert (
        batch_rows(
            _kernel("dest_per_sqkm_per_10kpop_cafe")(
                _CTX, {"per_sqkm": {r: 2.5}, "population": {r: 0.0}}, None
            )
        )
        == []
    )
