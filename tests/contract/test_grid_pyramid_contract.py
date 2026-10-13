"""The stored grid block pyramid holds the blocks the PMTiles bake builds.

Both engines, row for row against the bake's own overview export: the same
blocks at every overview zoom, the same first-member id and name, the same mean
population. A cell grid straddling (0, 0) puts members on negative block keys,
where integer division would round the wrong way; one cell has no population.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import shapely.geometry
import shapely.wkb

from ghsci.spatial.grid_pyramid import (
    current_grid_pyramid,
    ensure_grid_pyramid,
    grid_pyramid_key,
)
from ghsci.spatial.pmtiles import PYRAMID_NATIVE_Z, pyramid_block_m
from tests._support.backends import open_backend, open_project
from tests._support.relationship_fixtures import containment, seed_group
from tests.contract.test_feature_observation_contract import (
    _feature_write,
    _obs_write,
    _seed,
)

pytestmark = pytest.mark.contract

# (handle, lon, lat, population): a and b share a block west of 0, c sits south
# of 0, d and e are far apart, f has no population at all.
_CELLS = (
    ("a", -0.0011, 0.0004, 10.0),
    ("b", -0.0004, 0.0004, 30.0),
    ("c", 0.0004, -0.0004, 60.0),
    ("d", 0.05, 0.03, 5.0),
    ("e", -0.07, -0.05, 0.0),
    ("f", 0.0021, 0.0004, None),
)
_HALF = 0.00025  # degrees: 28 m, so no two cells overlap


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as backend:
        yield open_project(backend).backend


def _seed_grid(
    backend: Any, cells: tuple[tuple[str, float, float, float | None], ...]
) -> list[Any]:
    ftype, src, run = _seed(backend)
    features = backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{handle}"
            ).model_copy(
                update={
                    "geometry_wkb_hex": shapely.wkb.dumps(
                        shapely.geometry.box(
                            lon - _HALF, lat - _HALF, lon + _HALF, lat + _HALF
                        )
                    ).hex()
                }
            )
            for handle, lon, lat, _ in cells
        ]
    )
    backend.observation.bulk_upsert_current_observations(
        [
            _obs_write(feature_id=feature.id, src_id=src, run_id=run, value_numeric=pop)
            for feature, (_, _, _, pop) in zip(features, cells, strict=True)
            if pop is not None
        ]
    )
    return list(features)


def _seed_region(backend: Any, members: list[Any]) -> None:
    [region], _, _, run = seed_group(backend, ["project_region"], type_slug="region")
    backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(region, member.id, run_id=run) for member in members]
    )


def _bake_overview_rows(backend: Any, tmp_path: Path) -> list[list[tuple[str, Any]]]:
    """The bake's overview levels, finest first, as sorted (id, population)."""
    paths = [tmp_path / f"level{i}.fgb" for i in range(PYRAMID_NATIVE_Z)]
    backend.feature.export_layer_overviews_flatgeobuf(
        type_slug="grid_cell",
        finest_block_m=pyramid_block_m(PYRAMID_NATIVE_Z - 1),
        output_paths=paths,
        include_observation="population_total",
    )
    from pyogrio.raw import read

    def rows(path: Path) -> list[tuple[str, Any]]:
        meta, _, _, fields = read(path, columns=["id", "population_total"])
        by_name = dict(zip(meta["fields"], fields, strict=True))
        pops = [None if p != p else float(p) for p in by_name["population_total"]]
        return sorted(zip((str(i) for i in by_name["id"]), pops, strict=True))

    return [rows(path) for path in paths]


def test_the_pyramid_holds_the_blocks_the_bake_exports(
    project_backend: Any, tmp_path: Path
) -> None:
    features = _seed_grid(project_backend, _CELLS)
    _seed_region(project_backend, features[:4])

    built = ensure_grid_pyramid(project_backend)

    assert built is not None
    assert built.cells == len(_CELLS)
    key = current_grid_pyramid(project_backend)
    assert key is not None
    bake = _bake_overview_rows(project_backend, tmp_path)
    blocks = 0
    for level, expected in enumerate(bake):
        rows = project_backend.feature.grid_block_rows(
            pyramid_key=key, z=PYRAMID_NATIVE_Z - 1 - level
        )
        blocks += len(rows)
        stored = sorted((row.id, row.population_total) for row in rows)
        assert [r[0] for r in stored] == [r[0] for r in expected], level
        for (_, ours), (_, theirs) in zip(stored, expected, strict=True):
            assert (
                ours == pytest.approx(theirs, rel=1e-12)
                if theirs is not None
                else ours is None
            )
    assert built.blocks == blocks
    # Negative keys land west and south of 0, as floor puts them; a and b share one.
    finest = project_backend.feature.grid_block_rows(
        pyramid_key=key, z=PYRAMID_NATIVE_Z - 1
    )
    by_id = {row.id: row for row in finest}
    a, b, c = (str(f.id) for f in features[:3])
    shared = by_id[min(a, b)]
    assert (shared.kx, shared.ky) == (-1, 0)
    assert shared.population_total == pytest.approx(20.0)
    assert (by_id[c].kx, by_id[c].ky) == (0, -1)


def test_building_again_for_the_same_grid_stores_nothing(project_backend: Any) -> None:
    _seed_grid(project_backend, _CELLS)
    assert ensure_grid_pyramid(project_backend) is not None
    key = grid_pyramid_key(project_backend)

    assert ensure_grid_pyramid(project_backend) is None
    assert grid_pyramid_key(project_backend) == key
    assert (
        project_backend.feature.build_grid_pyramid(pyramid_key=key, scope=None) is None
    )


def test_a_changed_population_replaces_the_pyramid(project_backend: Any) -> None:
    features = _seed_grid(project_backend, _CELLS[:3])
    ensure_grid_pyramid(project_backend)
    before = current_grid_pyramid(project_backend)
    assert before is not None

    _, src, run = _seed(project_backend)
    project_backend.observation.bulk_upsert_current_observations(
        [
            _obs_write(
                feature_id=features[0].id, src_id=src, run_id=run, value_numeric=99.0
            )
        ]
    )
    after_key = grid_pyramid_key(project_backend)

    assert after_key != before
    assert current_grid_pyramid(project_backend) is None
    built = ensure_grid_pyramid(project_backend)
    assert built is not None and built.cells == 3
    assert current_grid_pyramid(project_backend) == after_key
    finest = project_backend.feature.grid_block_rows(
        pyramid_key=after_key, z=PYRAMID_NATIVE_Z - 1
    )
    # a shares its block with b (population 30): the block mean moves with it.
    assert 64.5 in {row.population_total for row in finest}
    # One pyramid per project: the previous one is gone with the rebuild.
    assert not project_backend.feature.grid_pyramid_exists(pyramid_key=before)
    assert project_backend.feature.grid_block_rows(pyramid_key=before, z=0) == []


def test_an_overview_tile_reads_the_stored_blocks(project_backend: Any) -> None:
    """The z11 tile north-east of (0, 0) holds the blocks of d and f, each a
    block of its own (so the block id IS the cell id), and not e's."""
    features = _seed_grid(project_backend, _CELLS)
    ensure_grid_pyramid(project_backend)
    key = current_grid_pyramid(project_backend)
    assert key is not None
    ids = {handle: str(f.id) for (handle, *_), f in zip(_CELLS, features, strict=True)}

    tile = project_backend.feature.read_layer_tile(
        type_slug="grid_cell",
        z=PYRAMID_NATIVE_Z - 1,
        x=1 << (PYRAMID_NATIVE_Z - 2),
        y=(1 << (PYRAMID_NATIVE_Z - 2)) - 1,
        include_observation="population_total",
        pyramid_key=key,
    )

    assert tile is not None
    assert ids["d"].encode() in tile
    assert ids["f"].encode() in tile
    assert ids["e"].encode() not in tile
    assert b"population_total" in tile
