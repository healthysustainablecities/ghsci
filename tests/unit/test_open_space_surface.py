"""Tier 2 — the surface legacy keeps origins out of (``open_space_surface``).

Legacy deletes every sample point that intersects ANY Area of Open Space
(``_07``: ``DELETE ... USING open_space_areas ... ST_Intersects``), public or not.
ghsci derives and stores the public areas only. ``legacy_v4_16`` asks the sample
point loader to build the whole surface from the OSM data in the network's CRS
(``all_areas_of_open_space``); the other methodologies keep the public features.
These tests pin which polygons are in the surface (against a transcription of
legacy's four cluster branches), what the function returns on a small OSM
extract, and what the loader keeps out under each setting.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import networkx as nx
import pyproj
import pytest
import shapely.geometry as sg
import shapely.ops
import shapely.wkb

from ghsci.loaders.builtins._open_space_def import LEGACY
from ghsci.loaders.builtins.open_space import (
    _OS,
    _cluster_public_aos,
    _in_legacy_aos,
    all_areas_of_open_space,
)
from ghsci.loaders.builtins.sample_point import (
    SamplePointLoader,
    SamplePointLoaderParams,
)
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    LoaderContext,
    StandardizedAsset,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)
from tests.unit.test_sample_point_loader import (
    _make_grid_upstream,
    _make_network_upstream,
    _make_open_space_upstream,
    _make_region_upstream_box,
)

pytestmark = pytest.mark.unit


def _space(
    *, public: bool, within: bool, linear: bool, acceptable: bool, water: bool
) -> _OS:
    s = _OS(
        element_type="way",
        element_id="1",
        tags={},
        geom=sg.box(0, 0, 10, 10),
        idx=0,
    )
    s.public_access, s.within_public = public, within
    s.linear_feature, s.acceptable_linear, s.linear_features = linear, acceptable, water
    return s


def _legacy_sql(
    public: bool, within: bool, linear: bool, acceptable: bool, water: bool
) -> bool:
    """The four ``clusters`` branches of ``_06_open_space_areas_setup``, written out.
    (``linear_features IS NULL`` is "not a pure water line".)"""
    branch1 = (
        (public or (not public and within and (acceptable or not linear)))
        and (not linear or acceptable)
        and not water
    )
    branch2 = not public and not within and not water
    branch3 = linear and not acceptable and public and not water
    branch4 = water
    return branch1 or branch2 or branch3 or branch4


def test_membership_equals_legacys_four_cluster_branches_for_every_flag_combination() -> (
    None
):
    for public, within, linear, acceptable, water in itertools.product(
        (True, False), repeat=5
    ):
        got = _in_legacy_aos(
            _space(
                public=public,
                within=within,
                linear=linear,
                acceptable=acceptable,
                water=water,
            )
        )
        assert got == _legacy_sql(public, within, linear, acceptable, water), (
            public,
            within,
            linear,
            acceptable,
            water,
        )


def test_the_public_pool_is_the_public_part_of_the_surface() -> None:
    """Whatever the public areas include is in the surface: the surface adds the
    pool that carries no public area, and nothing is taken away."""
    for flags in itertools.product((True, False), repeat=5):
        public, within, linear, acceptable, water = flags
        space = _space(
            public=public,
            within=within,
            linear=linear,
            acceptable=acceptable,
            water=water,
        )
        if _cluster_public_aos([space], LEGACY):
            assert _in_legacy_aos(space), flags


# ---------------------------------------------------------------------------
# On a small OSM extract
# ---------------------------------------------------------------------------

_TO_LONLAT = pyproj.Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)


def _lonlat_box(x0: float, y0: float, x1: float, y1: float) -> sg.Polygon:
    """A box given in EPSG:3857 metres, as lon/lat."""
    return shapely.ops.transform(_TO_LONLAT.transform, sg.box(x0, y0, x1, y1))


def _write_osm(path: Path, rows: list[tuple[str, dict[str, str], sg.Polygon]]) -> None:
    from ghsci.storage.duckdb.spatial_session import spatial_session

    values = ",\n".join(
        "('{fid}', MAP([{keys}], [{vals}]), ST_GeomFromText('{wkt}'))".format(
            fid=fid,
            keys=", ".join(f"'{k}'" for k in tags),
            vals=", ".join(f"'{v}'" for v in tags.values()),
            wkt=poly.wkt,
        )
        for fid, tags, poly in rows
    )
    with spatial_session() as con:
        con.execute(
            f"COPY (SELECT * FROM (VALUES {values}) AS t(feature_id, tags, geometry)) "
            f"TO '{path}' (FORMAT PARQUET)"
        )


def _osm_upstream(parquet: Path) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    return LoaderRunResult(
        loader_cls=type("FakeOsm", (), {}),
        spec=LoaderSpec(
            provider="OpenStreetMap",
            integration_role="osm",
            transformation_steps=["raw_fetch", "standardize", "to_curated"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={},
        standardized_asset=StandardizedAsset(
            path=parquet,
            contract="vector_v1",
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
        ),
    )


# 100 m squares in EPSG:3857 metres, around the projection's origin.
# (Edges between the 30 m sample positions, so no point sits on a boundary.)
_PARK = (-15, -50, 85, 50)  # leisure=park, public
_GARDEN = (315, -50, 415, 50)  # leisure=garden: open space, not public
_IN_PARK = (10, -20, 50, 20)  # a garden inside the park
_WATER = (600, -50, 700, 50)  # natural=water: not open space


@pytest.fixture
def osm_parquet(tmp_path: Path) -> Path:
    path = tmp_path / "osm.parquet"
    _write_osm(
        path,
        [
            ("way/1", {"leisure": "park"}, _lonlat_box(*_PARK)),
            ("way/2", {"leisure": "garden"}, _lonlat_box(*_GARDEN)),
            ("way/3", {"leisure": "garden"}, _lonlat_box(*_IN_PARK)),
            ("way/4", {"natural": "water"}, _lonlat_box(*_WATER)),
        ],
    )
    return path


def test_the_surface_has_the_public_park_and_the_private_garden_but_not_water(
    osm_parquet: Path,
) -> None:
    surface = all_areas_of_open_space(
        osm_parquet, sg.box(-0.01, -0.01, 0.01, 0.01), "EPSG:3857"
    )
    union = shapely.ops.unary_union(surface)
    assert union.contains(sg.Point(30, 0))  # the park
    assert union.contains(sg.Point(350, 0))  # the garden: not public, still open space
    assert not union.intersects(sg.Point(650, 0))  # water is not open space
    assert not union.intersects(sg.Point(200, 0))  # nothing there
    assert union.area == pytest.approx(2 * 100 * 100, rel=1e-6)


# ---------------------------------------------------------------------------
# In the sample point loader
# ---------------------------------------------------------------------------


def _street() -> nx.MultiDiGraph:
    """One 450 m street along y = 0, points every 30 m: x = 0, 30, ..., 450."""
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    g.add_node(1, x=0, y=0)
    g.add_node(2, x=450, y=0)
    g.add_edge(1, 2, key=0, highway="residential")
    return g


def _kept_x(tmp_path: Path, parquet: Path, **params: Any) -> list[float]:
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            interval_m=30.0,
            grid_crs="EPSG:3857",
            exclude_open_space=True,
            **params,
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": _make_region_upstream_box(sg.box(-0.01, -0.01, 0.01, 0.01)),
            "network": _make_network_upstream(_street(), tmp_path),
            "raster_grid": _make_grid_upstream(num_cells=4),
            # ghsci's own public areas: the park only (as OpenSpaceLoader would emit).
            "open_space": _make_open_space_upstream([_lonlat_box(*_PARK)]),
            "osm": _osm_upstream(parquet),
        },
    )
    return sorted(
        round(shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)).x)
        for f in batch.features
    )


def test_public_surface_keeps_points_out_of_public_parks_only(
    tmp_path: Path, osm_parquet: Path
) -> None:
    kept = _kept_x(tmp_path, osm_parquet)
    assert [x for x in range(0, 451, 30) if x not in kept] == [0, 30, 60]  # the park
    assert 330 in kept and 360 in kept and 390 in kept  # the garden's points stay


def test_all_areas_surface_keeps_points_out_of_private_gardens_too(
    tmp_path: Path, osm_parquet: Path
) -> None:
    kept = _kept_x(tmp_path, osm_parquet, open_space_surface="all_areas")
    assert [x for x in range(0, 451, 30) if x not in kept] == [0, 30, 60, 330, 360, 390]
    assert 90 in kept and 120 in kept and 420 in kept


def test_the_open_space_surface_leaves_the_loader_parameters_as_they_were() -> None:
    plain = SamplePointLoaderParams(feature_type_id=str(uuid4()), grid_crs="EPSG:4326")
    assert "open_space_surface" not in plain.model_dump()
    ruled = SamplePointLoaderParams(
        feature_type_id=str(uuid4()),
        grid_crs="EPSG:4326",
        open_space_surface="all_areas",
    )
    assert ruled.model_dump(mode="json")["open_space_surface"] == "all_areas"
    assert (
        SamplePointLoaderParams.model_validate(ruled.model_dump(mode="json")) == ruled
    )
