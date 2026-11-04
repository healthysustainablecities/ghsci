"""A dynamic grid tile carries an indicator's values exactly as the bake does.

Both engines, decoded from the tile bytes they serve: a native cell carries its
own value; an overview block carries the bake's own aggregate of its members —
plain mean, population-weighted for a weighted slug, the largest for a count —
read back from the bake's overview export at every zoom. Only cells inside the reporting scope
count. The cells straddle (0, 0), so blocks sit on negative keys too.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import shapely.geometry
import shapely.wkb

from ghsci.indicators.reporting_scope import reporting_scope_feature_ids
from ghsci.spatial.grid_pyramid import current_grid_pyramid, ensure_grid_pyramid
from ghsci.spatial.pmtiles import PYRAMID_NATIVE_Z, pyramid_block_m
from ghsci.storage.ids import IndicatorResultSetId
from ghsci.storage.interfaces.feature import TileIndicator
from tests._support.backends import open_backend, open_project
from tests._support.mvt import decode
from tests._support.relationship_fixtures import containment, seed_group
from tests.contract.test_feature_observation_contract import (
    _feature_write,
    _obs_write,
    _seed,
    _seed_indicator_values,
)

pytestmark = pytest.mark.contract

# (handle, lon, lat, population, plain value, weighted value). 5.5 km squares,
# large enough to survive tile quantisation down to z3. e and f sit outside the
# analysis region, so their values never count; d has no plain value.
_CELLS = (
    ("a", -0.11, 0.03, 10.0, 1.0, 100.0),
    ("b", -0.04, 0.03, 30.0, 2.0, 0.0),
    ("c", 0.04, -0.03, 60.0, 6.0, 50.0),
    ("d", 0.6, 0.4, 5.0, None, 80.0),
    ("e", -0.8, -0.5, 0.0, 9.0, 9.0),
    ("f", 0.11, 0.03, None, 4.0, 4.0),
)
_IN_SCOPE = 4
_HALF = 0.025


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as backend:
        yield open_project(backend).backend


def _seed_city(
    backend: Any,
) -> tuple[list[Any], str, TileIndicator, TileIndicator, TileIndicator]:
    ftype, src, run = _seed(backend)
    features = backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{h}"
            ).model_copy(
                update={
                    "geometry_wkb_hex": shapely.wkb.dumps(
                        shapely.geometry.box(
                            lon - _HALF, lat - _HALF, lon + _HALF, lat + _HALF
                        )
                    ).hex()
                }
            )
            for h, lon, lat, *_ in _CELLS
        ]
    )
    backend.observation.bulk_upsert_current_observations(
        [
            _obs_write(feature_id=f.id, src_id=src, run_id=run, value_numeric=cell[3])
            for f, cell in zip(features, _CELLS, strict=True)
            if cell[3] is not None
        ]
    )
    [region], _, _, region_run = seed_group(
        backend, ["project_region"], type_slug="region"
    )
    backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(region, f.id, run_id=region_run) for f in features[:_IN_SCOPE]]
    )
    _seed_indicator_values(
        backend,
        slug="plain_b",
        values=[(f.id, cell[4]) for f, cell in zip(features, _CELLS, strict=True)],
    )
    _seed_indicator_values(
        backend,
        slug="score_a",
        values=[(f.id, cell[5]) for f, cell in zip(features, _CELLS, strict=True)],
        aggregation_method="weighted_mean",
    )
    _seed_indicator_values(
        backend,
        slug="count_c",
        values=[(f.id, cell[4]) for f, cell in zip(features, _CELLS, strict=True)],
        unit="count",
        aggregation_method="sum",
    )
    sets = backend.indicator_result.current_succeeded_sets_by_slug(
        network_mode="walking"
    )
    ensure_grid_pyramid(backend)
    key = current_grid_pyramid(backend)
    assert key is not None
    return (
        list(features),
        key,
        TileIndicator(IndicatorResultSetId(sets["plain_b"].id), "plain_b", "mean"),
        TileIndicator(IndicatorResultSetId(sets["score_a"].id), "score_a", "weighted"),
        TileIndicator(IndicatorResultSetId(sets["count_c"].id), "count_c", "peak"),
    )


def _tiles_over_cells(z: int) -> list[tuple[int, int]]:
    """Every tile at ``z`` the seeded cells touch."""
    n = 1 << z

    def tile(lon: float, lat: float) -> tuple[int, int]:
        r = math.radians(lat)
        return (
            int((lon + 180) / 360 * n),
            int((1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * n),
        )

    lons = [c[1] for c in _CELLS]
    lats = [c[2] for c in _CELLS]
    x0, y1 = tile(min(lons) - _HALF, min(lats) - _HALF)
    x1, y0 = tile(max(lons) + _HALF, max(lats) + _HALF)
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def _served(backend: Any, key: str, indicator: TileIndicator, z: int) -> dict[str, Any]:
    """id -> the indicator attribute, over every tile at ``z`` (absent: no value)."""
    out: dict[str, Any] = {}
    for x, y in _tiles_over_cells(z):
        tile = backend.feature.read_layer_tile(
            type_slug="grid_cell",
            z=z,
            x=x,
            y=y,
            include_observation="population_total",
            pyramid_key=key,
            indicator=indicator,
        )
        for props in decode(tile or b"").get("grid_cell", []):
            out[props["id"]] = props.get(indicator.slug)
    return out


def test_a_native_tile_carries_each_cells_own_value(project_backend: Any) -> None:
    features, key, plain, weighted, count = _seed_city(project_backend)
    ids = [str(f.id) for f in features]

    for indicator, column in ((plain, 4), (weighted, 5), (count, 4)):
        served = _served(project_backend, key, indicator, PYRAMID_NATIVE_Z)
        assert set(served) == set(ids)
        for i, cell in enumerate(_CELLS):
            expected = cell[column] if i < _IN_SCOPE else None
            assert served[ids[i]] == expected, (indicator.slug, cell[0])


def test_overview_blocks_carry_the_values_the_bake_exports(
    project_backend: Any, tmp_path: Path
) -> None:
    _, key, plain, weighted, count = _seed_city(project_backend)
    paths = [tmp_path / f"level{i}.fgb" for i in range(PYRAMID_NATIVE_Z)]
    project_backend.feature.export_layer_overviews_flatgeobuf(
        type_slug="grid_cell",
        finest_block_m=pyramid_block_m(PYRAMID_NATIVE_Z - 1),
        output_paths=paths,
        include_observation="population_total",
        include_indicators=("plain_b", "score_a", "count_c"),
        indicator_scope=reporting_scope_feature_ids(project_backend, "grid_cell"),
    )
    from pyogrio.raw import read

    for level, path in enumerate(paths):
        z = PYRAMID_NATIVE_Z - 1 - level
        meta, _, _, fields = read(path, columns=["id", "plain_b", "score_a", "count_c"])
        bake = dict(zip(meta["fields"], fields, strict=True))
        for indicator in (plain, weighted, count):
            served = _served(project_backend, key, indicator, z)
            expected = {
                str(i): (None if v != v else float(v))
                for i, v in zip(bake["id"], bake[indicator.slug], strict=True)
            }
            # Below z3 the 5.5 km blocks quantise to nothing in a tile, as in
            # the archive; every block from there up must be served.
            if z >= 3:
                assert set(served) == set(expected), (indicator.slug, z)
            for block_id, value in served.items():
                want = expected[block_id]
                if want is None:
                    assert value is None, (indicator.slug, z, block_id)
                else:
                    assert value == pytest.approx(want, rel=1e-12), (indicator.slug, z)


def test_a_block_of_a_count_shows_its_busiest_cell(project_backend: Any) -> None:
    """a (1) and b (2) share a block at z3. The mean of the same values is 1.5: on a
    sparse count, a fraction under every class of the map."""
    _, key, plain, _, count = _seed_city(project_backend)
    assert 1.5 in _served(project_backend, key, plain, 3).values()
    shown = set(_served(project_backend, key, count, 3).values())
    assert 2.0 in shown
    assert 1.5 not in shown


def test_an_indicator_tile_needs_the_stored_pyramid(project_backend: Any) -> None:
    _, _, plain, _, _ = _seed_city(project_backend)
    with pytest.raises(ValueError, match="stored pyramid"):
        project_backend.feature.read_layer_tile(
            type_slug="grid_cell", z=12, x=2047, y=2047, indicator=plain
        )
