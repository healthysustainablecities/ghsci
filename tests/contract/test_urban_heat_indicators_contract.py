"""Tier 3 — the heat slugs through the real worker, on both engines.

The sub-indices, index and class publish ``UrbanHeatLoader``'s layers of legacy's
values as written; the most vulnerable share and the measured share read the class's
and the index's results; land surface temperature reaches the city and its areas
through a step that stores no values.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
import shapely.wkb

import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.indicators._analysed_cells import PLANAR_FRACTION_ATTRIBUTE
from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators.builtins.urban_heat import (
    CLASS_SLUG,
    GUHVI_SLUG,
    HEAT_SUB_INDICES,
    MEASURED_SLUG,
    MOST_VULNERABLE_SLUG,
)
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import ObservationInput
from ghsci.loaders.builtins._heat_keys import LEGACY_RESULT_KEYS
from ghsci.storage.errors import GridLayerUnavailable
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.testing.synthetic import seed_synthetic_city
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.grid import LATTICE, write_layer
from tests._support.indicator_results import stored_values
from tests.contract.test_custom_areas_contract import _closure, _halves, _seed_areas

#: Cells from coolest to hottest; the first has no index (legacy wrote none).
CELLS = 6
LAYERS: dict[str, list[float | None]] = {
    "lst_c": [20.0, 30.0, 32.0, 34.0, 36.0, 40.0],
    LEGACY_RESULT_KEYS["hei"]: [None, 10.0, 20.0, 40.0, 60.0, 100.0],
    LEGACY_RESULT_KEYS["hsi"]: [None, 12.0, 22.0, 32.0, 42.0, 52.0],
    LEGACY_RESULT_KEYS["aci"]: [None, 5.0, 15.0, 25.0, 35.0, 40.0],
    LEGACY_RESULT_KEYS["guhvi"]: [None, 9.0, 19.0, 32.3, 45.7, 64.0],
    LEGACY_RESULT_KEYS["guhvi_class"]: [None, 1.0, 2.0, 3.0, 4.0, 5.0],
}


@pytest.fixture
def project_backend(
    backend_kind: str, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b, project_id).backend, project_id


def _seed(backend: Any) -> list[Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="grid_cell", geometry_family="polygon"
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="urban_heat",
        provider="derived",
        storage_type="raster",
        integration_role="custom",
        loader="urban_heat",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "heat",
            "attribution": "x",
            "license": "Unknown",
            "citations": [],
        },
    )
    run = ingestion_run(backend)
    rows = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=shapely.wkb.dumps(
                    sg.box(9.0 + i * 0.01, 45.0, 9.01 + i * 0.01, 45.01)
                )
                .hex()
                .upper(),
                source_record_ref=f"cell_{i}",
                attributes_json={PLANAR_FRACTION_ATTRIBUTE: 1.0, "row": 0, "col": i},
                valid_from=datetime.now(UTC),
            )
            for i in range(CELLS)
        ]
    )
    backend.grid_layers.record_grid(LATTICE)
    for key, values in LAYERS.items():
        write_layer(backend, key, {r.id: v for r, v in zip(rows, values, strict=True)})
    return rows


def _worker(backend: Any, project_id: ProjectId) -> IndicatorWorker:
    return IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )


@pytest.mark.contract
def test_from_the_sub_indices_to_the_most_vulnerable_cells(
    project_backend: tuple[Any, ProjectId],
) -> None:
    backend, project_id = project_backend
    rows = _seed(backend)
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = _worker(backend, project_id)

    def run(slug: str) -> dict[Any, float]:
        result_set = worker.run_indicator(slug)
        assert result_set.status == "succeeded", slug
        return stored_values(backend, result_set)

    for index, key in zip(HEAT_SUB_INDICES, ("hei", "hsi", "aci"), strict=True):
        assert _by_cell(run(index.slug), rows) == LAYERS[LEGACY_RESULT_KEYS[key]]
    assert _by_cell(run(GUHVI_SLUG), rows) == LAYERS[LEGACY_RESULT_KEYS["guhvi"]]
    assert _by_cell(run(CLASS_SLUG), rows) == [None, 1.0, 2.0, 3.0, 4.0, 5.0]
    assert _by_cell(run(MOST_VULNERABLE_SLUG), rows) == [None, 0, 0, 0, 0, 100.0]
    assert _by_cell(run(MEASURED_SLUG), rows) == [0, 100.0, 100.0, 100.0, 100.0, 100.0]


@pytest.mark.contract
def test_an_indicator_whose_layer_is_gone_fails_with_its_reason(
    backend_kind: str, tmp_path: Path
) -> None:
    with open_backend(backend_kind, tmp_path) as home:
        project_id = ProjectId(uuid4())
        backend = open_project(home, project_id).backend
        _seed(backend)
        backend.indicator_catalog.sync(indicator_registry.to_manifest())
        folder = home.project_lifecycle.grid_dir(project_id)
        (folder / f"{backend.grid_layers.digest('lst_c')}.tif").unlink()

        with pytest.raises(GridLayerUnavailable, match="lst_c"):
            _worker(backend, project_id).run_indicator("urban_heat_land_surface_temp_c")
        # the others still stand
        assert _worker(backend, project_id).run_indicator(GUHVI_SLUG).status == (
            "succeeded"
        )


def _heat_input(**how: Any) -> IndicatorSpec:
    return IndicatorSpec(
        slug="heat_probe",
        name="Heat probe",
        computation_kind="direct",
        implementation_ref="tests:heat_probe",
        result_grain="grid_cell",
        value_type="numeric",
        inputs={
            "heat": ObservationInput(
                **{"attribute_key": "lst_c", "feature_type_slug": "grid_cell"} | how
            )
        },
    )


@pytest.mark.contract
def test_how_an_input_reads_a_layer(project_backend: tuple[Any, ProjectId]) -> None:
    backend, _ = project_backend
    rows = _seed(backend)
    guhvi = LEGACY_RESULT_KEYS["guhvi"]

    def read(**how: Any) -> Any:
        resolver = InputResolver(backend, indicator_registry)
        found = resolver.resolve(_heat_input(**how), scenario_id=None)
        return found["heat"].data

    by_id = {r.id: v for r, v in zip(rows, LAYERS[guhvi], strict=True)}
    assert read(attribute_key=guhvi, projection="values_with_nulls") == by_id
    assert read(attribute_key=guhvi, projection="values") == {
        fid: v for fid, v in by_id.items() if v is not None
    }
    # not computed: only an optional input may go without
    assert read(attribute_key="imr", projection="values", required=False) == {}
    with pytest.raises(GridLayerUnavailable, match="imr"):
        read(attribute_key="imr", projection="values")
    # a layer has no row to group or to hand over
    for how in ({"grouped_by": "region"}, {}):
        with pytest.raises(GridLayerUnavailable, match="lst_c"):
            read(**how)


_POP_LST = "pop_urban_heat_land_surface_temp_c"
_AREA_LST = "area_pop_urban_heat_land_surface_temp_c"
#: The city's and each half's population-weighted temperature, by methodology; read
#: off the catalog where the grid step was a persisted indicator, so the hidden step
#: must give the same.
_PINNED = {
    "legacy_v0": (32.826418, (29.455579, 34.452447)),
    "legacy_v4_16": (31.998823, (29.455579, 34.452447)),
}


@pytest.mark.contract
@pytest.mark.parametrize("methodology", sorted(_PINNED))
def test_pop_lst_values_pinned(
    backend_kind: str,
    tmp_path: Path,
    methodology: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The city's and each area's population-weighted land surface temperature, from
    a first run and from a later one that reuses its sets: the areas, added between
    the two, read the grid step only through the reused set."""
    with open_backend(backend_kind, tmp_path) as home:
        project_id = ProjectId(uuid4())
        backend = open_project(home, project_id).backend
        backend.indicator_catalog.sync(indicator_registry.to_manifest())
        seed_synthetic_city(
            backend, scale="small", config_snapshot_id=ConfigSnapshotId(uuid4())
        )
        x0, y0, x1, y1 = shapely.wkb.loads(
            backend.feature.list_current_features(feature_type_slug="region")[
                0
            ].geometry_wkb_hex
        ).bounds
        # warmer to the east and the north, the same on any engine
        east, lst = {}, {}
        for cell in backend.feature.list_current_features(
            feature_type_slug="grid_cell"
        ):
            centre = shapely.wkb.loads(cell.geometry_wkb_hex).centroid
            east[cell.id] = (centre.x - x0) / (x1 - x0)
            lst[cell.id] = 25 + 10 * east[cell.id] + 4 * (centre.y - y0) / (y1 - y0)
        write_layer(backend, "lst_c", lst)
        # The synthetic city's squares are all whole. Half of each western one's
        # people live outside, which only legacy_v4_16 counts.
        monkeypatch.setattr(
            backend.feature,
            "list_current_feature_attribute",
            lambda **_kw: {cell: 0.5 if e < 0.5 else 1.0 for cell, e in east.items()},
        )
        city, areas = _PINNED[methodology]

        def run(*slugs: str) -> dict[str, Any]:
            worker = _worker(backend, project_id)
            sets = {
                s: worker.run_indicator(s, methodology=methodology)
                for s in _closure(*slugs)
            }
            assert {s.status for s in sets.values()} == {"succeeded"}
            return sets

        first = run(_POP_LST)
        [of_city] = stored_values(backend, first[_POP_LST]).values()
        assert of_city == pytest.approx(city, abs=1e-4)

        by_name = {a.id: a.name for a in _seed_areas(backend, _halves(backend))}
        again = run(_POP_LST, _AREA_LST)
        assert {s: again[s].id for s in first} == {s: r.id for s, r in first.items()}
        [of_city] = stored_values(backend, again[_POP_LST]).values()
        assert of_city == pytest.approx(city, abs=1e-4)
        of_areas = stored_values(backend, again[_AREA_LST])
        got = tuple(v for _, v in sorted((by_name[a], v) for a, v in of_areas.items()))
        assert got == pytest.approx(areas, abs=1e-4)


def _by_cell(values: dict[Any, float], rows: list[Any]) -> list[float | None]:
    return [values.get(row.id) for row in rows]
