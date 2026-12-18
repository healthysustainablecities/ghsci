"""Tier 4 — areas that tile the region add up to it (ADR 0021, "Additivity is a test").

A synthetic city through the real resolver, loaders and indicator kernels on a real
store: an irregular pentagon near Las Palmas (not axis-aligned, so canonical grid cells
straddle it), an uneven population raster on GHS-POP's grid but 50 m off its phase (so
the canonical cells are allocated off-frame and share their people by source pixel,
``population_share_basis == "pixels"``, and a cell's people share differs from its area
share), a street lattice written as an OSM PBF, and an 8-area file that tiles the
region: its bbox cut 4 × 2 and clipped to it.

Under the GHSCI method (``legacy_v0``) the areas' people add up to the region's, the
region's people-weighted access is the areas' people-weighted mean of theirs, and the
areas' destination and intersection counts add up to the region's exactly, with
destinations on the corners and edges the areas share and on grid-cell corners, and
street intersections on the region's boundary and where areas meet. Under legacy GHSCI
4.16 the region counts its border cells whole, so the areas do not add up, and the area
summary says so; its destinations still do: a point on an edge areas share counts once
under every methodology (ADR 0021).

Totals only, not cells: geodesic area does not add where an area edge splits a region
edge, so no per-cell identity is expected (task 9 ruling 3).

Destinations come from a test loader rather than the PBF: OSM stores coordinates to
1e-7°, which moves a point off the vertex it should sit on. The street intersections
placed on edges sit on vertices that 1e-7° holds exactly (``EDGE_INTERSECTIONS``), and
are counted unconsolidated (``intersection_count_tolerance_m=None``): a 12 m cluster's
centroid is a buffered polygon's, a rounding error off the node, so off the edge. The street network,
sample points and the rest come from the real chain; ``GreennessLoader`` and
``UrbanHeatLoader`` (satellite imagery, online) are left out.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import geopandas as gpd
import numpy as np
import osmium
import pyproj
import pytest
import rasterio
import shapely
from osmium.osm.mutable import Node, Way
from rasterio.transform import from_origin
from shapely.geometry import Polygon

import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)

# Registered before ``isolate_loaders`` saves the registry: the resolver imports these
# lazily, and one first imported inside the isolation would be gone after it.
import ghsci.loaders.builtins.custom_areas
import ghsci.loaders.builtins.greenness
import ghsci.loaders.builtins.hot_season
import ghsci.loaders.builtins.ndvi_year
import ghsci.loaders.builtins.network
import ghsci.loaders.builtins.open_space
import ghsci.loaders.builtins.poi
import ghsci.loaders.builtins.sample_point  # noqa: F401
from ghsci.api.area_summary import AreaSummaryResponse, area_summary
from ghsci.api.indicator_service import IndicatorListItem
from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins._spatial_ops import region_in
from ghsci.indicators.builtins.city_profile import _network_intersection_points
from ghsci.indicators.config import indicator_params_by_slug
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.methodology import resolve_methodology
from ghsci.indicators.planner import catalog_execution_order
from ghsci.loaders import CuratedWriteBatch, LoaderContext, source_loader
from ghsci.loaders.builtins.region import analysis_region
from ghsci.orchestration import Orchestrator, resolve_apply_args
from ghsci.orchestration.publication import ServingArtifactConfig
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.settings import CRSReference, RegionFromWKT, StreetNetworkConfig
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.indicators import IndicatorSettings
from ghsci.spatial.geo import reproject_many
from ghsci.spatial.snapshots import SAMPLE_POINT_RESULTS_NAME
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_osm_source, make_population_source, make_project_config
from tests._support.backends import CONTRACT_BACKENDS, open_backend
from tests._support.control_plane import seed_project
from tests._support.progress import plane_progress
from tests._support.stub_chain import isolate_loaders

pytestmark = [pytest.mark.integration, pytest.mark.pipeline]

REL_TOL = 3.1e-8
"""Σ area_population against region_population, and the people-weighted access mean:
10× the largest relative gap the first run measured (3.05e-9 on the people, 4.4e-11 on
the access mean, the same on DuckDB and Postgres), which failed 1e-9 on tolerance only.
The people gap comes from the cells an area edge cuts inside the region: the region
gives each its whole people share (1, no raster read), the areas split it into pieces
whose shares are exactextract sums and add to 1 within ~5e-7 each."""

REGION = Polygon(
    [
        (-15.442, 28.100),
        (-15.421, 28.096),
        (-15.412, 28.108),
        (-15.425, 28.121),
        (-15.440, 28.116),
    ]
)
"""About 2.9 × 2.8 km of Las Palmas latitude (UTM 28N), no edge on a grid line."""

_X0, _Y0, _X1, _Y1 = REGION.bounds
_XS = np.linspace(_X0, _X1, 5)
_YS = np.linspace(_Y0, _Y1, 3)
_XM = (_XS[:-1] + _XS[1:]) / 2
_YM = (_YS[:-1] + _YS[1:]) / 2


def _tile(i: int, j: int) -> Polygon:
    """Lattice cell ``(i, j)`` with a vertex at the middle of each edge, taken from the
    shared ``_XM``/``_YM``, so two neighbours hold the same middle vertex."""
    x0, x1, xm = _XS[i], _XS[i + 1], _XM[i]
    y0, y1, ym = _YS[j], _YS[j + 1], _YM[j]
    return Polygon(
        [(x0, y0), (xm, y0), (x1, y0), (x1, ym), (x1, y1), (xm, y1), (x0, y1), (x0, ym)]
    )


TILES = [_tile(i, j).intersection(REGION) for j in range(2) for i in range(4)]
"""The region's bbox cut 4 × 2 and clipped to it: eight areas that tile the region."""

SHARED_POINTS = [
    (float(x), float(y))
    for x, y in [
        # Where four areas meet.
        *((_XS[i], _YS[1]) for i in (1, 2, 3)),
        # The middles of the edges two areas share.
        *((_XS[i], _YM[j]) for i in (1, 2, 3) for j in (0, 1)),
        *((_XM[i], _YS[1]) for i in range(4)),
    ]
    if REGION.buffer(-1e-4).contains(shapely.Point(x, y))
]
"""Points on edges two or more areas share. Vertices of each of those areas, so on
their edges in any CRS: a point mid-edge but no vertex leaves the edge on
reprojection, which bends the line through it but not the chord."""

EDGE_INTERSECTIONS = [(-15.425, 28.121), (float(_XS[2]), float(_YS[1]))]
"""Street junctions placed on edges: a vertex of the region (on its boundary, inside
one area) and the corner where four areas meet. Both are multiples of 1e-7°, so the
PBF keeps them exactly."""

CATEGORY = "convenience"
ACCESS = "pop_pct_access_500m_convenience_score"
SLUGS = (
    "region_population",
    "area_population",
    "intersection_count",
    "area_intersection_count",
    ACCESS,
    f"area_{ACCESS}",
)
_SEED = 20261108


@dataclass(frozen=True)
class City:
    """What one run of the tiled city computed, read back from the store."""

    region_population: float
    area_population: dict[Any, float]
    region_access: float
    area_access: dict[Any, float]
    whole_cell_population: float
    """Σ people over every grid cell that touches the region, from the geometry."""
    share_bases: set[str | None]
    people_share_differs: bool
    """Some area's people share of a cell is not its area share of it."""
    destinations_on_shared_edges: int
    destinations_on_cell_corners: int
    region_intersections: float
    area_intersections: dict[Any, float]
    intersections_on_region_boundary: int
    intersections_in_region: int
    """The fixture's junctions the region covers (boundary included)."""
    intersections_on_shared_edges: int
    """Street intersections exactly on the region's boundary and on an edge two or
    more areas share, in the network's CRS, where the kernels count them."""
    summary: AreaSummaryResponse


def _write_population(path: Path) -> None:
    """GHS-POP's CRS and 100 m pixels, origin 50 m off its lattice; uneven people,
    a fifth of the pixels empty."""
    to_mollweide = pyproj.Transformer.from_crs(
        "EPSG:4326", "ESRI:54009", always_xy=True
    )
    xs, ys = to_mollweide.transform(
        [_X0 - 0.01, _X1 + 0.01, _X0 - 0.01, _X1 + 0.01],
        [_Y0 - 0.01, _Y0 - 0.01, _Y1 + 0.01, _Y1 + 0.01],
    )
    west = math.floor(min(xs) / 100.0) * 100.0 + 50.0
    north = math.ceil(max(ys) / 100.0) * 100.0 + 50.0
    width = math.ceil((max(xs) - west) / 100.0) + 2
    height = math.ceil((north - min(ys)) / 100.0) + 2
    rng = np.random.default_rng(_SEED)
    people = rng.integers(0, 300, size=(height, width)).astype("float32")
    people[rng.random((height, width)) < 0.2] = 0.0
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="float32",
        crs="ESRI:54009",
        transform=from_origin(west, north, 100.0, 100.0),
        nodata=-200.0,
    ) as dst:
        dst.write(people, 1)


def _write_streets(path: Path) -> None:
    """A lattice of residential streets every ~150 m over the region and a margin,
    and a junction of three streets at each of ``EDGE_INTERSECTIONS``, each street
    to one of the three nearest lattice nodes inside the region. The header carries
    bounds, which legacy GHSCI's network build reads."""
    step = 0.0015
    lons = np.arange(_X0 - 0.006, _X1 + 0.006, step)
    lats = np.arange(_Y0 - 0.006, _Y1 + 0.006, step)
    header = osmium.io.Header()
    header.add_box(
        osmium.osm.Box(
            osmium.osm.Location(-16.0, 27.5), osmium.osm.Location(-15.0, 28.5)
        )
    )
    header.set("osmosis_replication_timestamp", "2026-01-01T00:00:00Z")
    node: dict[tuple[int, int], int] = {}
    with osmium.SimpleWriter(str(path), header=header, overwrite=True) as writer:
        for i, lon in enumerate(lons):
            for j, lat in enumerate(lats):
                node[i, j] = len(node) + 1
                writer.add_node(Node(id=node[i, j], location=(lon, lat)))
        inner = REGION.buffer(-1e-4)
        lattice = [
            (key, lon, lat)
            for key, (lon, lat) in (
                ((i, j), (lons[i], lats[j]))
                for i in range(len(lons))
                for j in range(len(lats))
            )
            if inner.contains(shapely.Point(lon, lat))
        ]
        spokes: list[tuple[int, int]] = []
        for x, y in EDGE_INTERSECTIONS:
            junction = len(node) + 1
            node["junction", len(spokes)] = junction
            writer.add_node(Node(id=junction, location=(x, y)))
            nearest = sorted(lattice, key=lambda n: math.hypot(n[1] - x, n[2] - y))
            spokes += [(junction, node[key]) for key, _, _ in nearest[:3]]
        street = 0
        for junction, end in spokes:
            street += 1
            writer.add_way(
                Way(id=street, nodes=[junction, end], tags={"highway": "residential"})
            )
        for i in range(len(lons)):
            street += 1
            nodes = [node[i, j] for j in range(len(lats))]
            writer.add_way(Way(id=street, nodes=nodes, tags={"highway": "residential"}))
        for j in range(len(lats)):
            street += 1
            nodes = [node[i, j] for i in range(len(lons))]
            writer.add_way(Way(id=street, nodes=nodes, tags={"highway": "residential"}))


def _write_areas(path: Path, areas: Sequence[Polygon] = tuple(TILES)) -> None:
    """A GeoPackage: its WKB keeps every coordinate's bits, where GeoJSON's 15
    significant digits move a shared vertex off the point placed on it."""
    gpd.GeoDataFrame(
        {"name": [f"Tile {k}" for k in range(len(areas))]},
        geometry=list(areas),
        crs="EPSG:4326",
    ).to_file(path, driver="GPKG")


def _destinations(cells: list[Any]) -> list[tuple[float, float]]:
    """Points on the areas' shared edges, on the corners of cells wholly inside the
    region, and scattered inside it (never on its own boundary)."""
    inside = [
        cell
        for cell in cells
        if (cell.attributes_json or {}).get("analysis_region_area_fraction") == 1.0
    ]
    corners = [
        shapely.from_wkb(cell.geometry_wkb_hex).exterior.coords[0]
        for cell in sorted(inside, key=lambda cell: cell.source_record_ref)[::10]
    ]
    rng = np.random.default_rng(_SEED)
    scattered = [
        (float(x), float(y))
        for x, y in rng.uniform([_X0, _Y0], [_X1, _Y1], size=(60, 2))
        if REGION.buffer(-1e-4).contains(shapely.Point(x, y))
    ]
    return SHARED_POINTS + [(float(x), float(y)) for x, y, *_ in corners] + scattered


def _shops_loader(categories: Sequence[str] = (CATEGORY,)) -> type:
    """Shops at exact coordinates, in place of ``PoiLoader``, of ``categories`` in
    turn (convenience stores only, by default). Registered on call, so only inside
    ``isolate_loaders``."""

    @source_loader(
        provider="derived",
        integration_role="poi",
        upstream_loaders=["region", "raster_grid"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["poi"],
    )
    class Shops:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            cells = [
                feature
                for feature in upstreams["raster_grid"].applied["features"]
                if feature.type_slug == "grid_cell"
            ]
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ctx.params["feature_type_id"],
                        type_slug="poi",
                        source_id=ctx.source_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=shapely.to_wkb(
                            shapely.Point(x, y), hex=True
                        ).upper(),
                        source_record_ref=f"shop:{index}",
                        attributes_json={
                            "category_id": categories[index % len(categories)]
                        },
                        valid_from=datetime.now(UTC),
                    )
                    for index, (x, y) in enumerate(_destinations(cells))
                ]
            )

    return Shops


def _stops_loader(stops: Sequence[tuple[float, float]]) -> type:
    """Timetabled stops at exact coordinates, in place of ``GtfsLoader`` (no feed to
    read). Registered on call, so only inside ``isolate_loaders``."""

    @source_loader(
        provider="derived",
        integration_role="gtfs",
        upstream_loaders=["region"],
        transformation_steps=["derive"],
        standardized_contract="gtfs_v1",
        produces_feature_types=["pt_stop"],
    )
    class Stops:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ctx.params["feature_type_id"],
                        type_slug="pt_stop",
                        source_id=ctx.source_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=shapely.to_wkb(
                            shapely.Point(x, y), hex=True
                        ).upper(),
                        source_record_ref=f"stop:{index}",
                        attributes_json={"headway_min": 10.0},
                        valid_from=datetime.now(UTC),
                    )
                    for index, (x, y) in enumerate(stops)
                ]
            )

    return Stops


def _closure(*slugs: str) -> list[str]:
    """``slugs`` and every result they read, in run order."""
    needed: set[str] = set()
    pending = list(slugs)
    while pending:
        slug = pending.pop()
        if slug not in needed:
            needed.add(slug)
            pending += [
                inp.dependency_indicator_slug
                for inp in indicator_registry.get_spec(slug).inputs.values()
                if isinstance(inp, IndicatorResultInput)
            ]
    return [slug for slug in catalog_execution_order() if slug in needed]


def run_city(
    backend: Any,
    tmp: Path,
    methodology: str,
    *,
    slugs: Sequence[str] = SLUGS,
    areas: Sequence[Polygon] = tuple(TILES),
    categories: Sequence[str] = (CATEGORY,),
    indicator_overrides: dict[str, dict[str, Any]] | None = None,
    stops: Sequence[tuple[float, float]] = (),
    snapshots: bool = False,
) -> tuple[Any, dict[str, Any], str]:
    """Run the tiled city's chain for ``slugs`` and what they read: the project
    backend, its current result sets by slug and the network mode. ``stops``: GTFS
    stops at those coordinates (none by default). ``snapshots``: also write the
    run's generation snapshot under ``tmp / "artifacts"`` (``per_point_file``)."""
    pop, streets, areas_path = (
        tmp / "pop.tif",
        tmp / "city.osm.pbf",
        tmp / "areas.gpkg",
    )
    _write_population(pop)
    _write_streets(streets)
    _write_areas(areas_path, areas)
    project_id = ProjectId(uuid4())
    config = make_project_config(
        codename=f"tiled-{str(project_id)[-12:]}",
        region=RegionFromWKT(wkt=REGION.wkt),
        metric_crs=CRSReference(id="EPSG:32628"),
        population=make_population_source(
            params={"source_path": str(pop), "validate_as_cog": False}
        ),
        osm=make_osm_source(params={"source_path": str(streets)}),
        custom_areas=CustomAreasConfig(path=str(areas_path)),
        indicators=IndicatorSettings(overrides=indicator_overrides or {}),
        methodology=methodology,
        street_network=StreetNetworkConfig(intersection_count_tolerance_m=None),
    )
    plane = SqliteControlPlane(tmp / "control.sqlite")
    backend.project_anchor.ensure(
        seed_project(plane.project_config, project_id, config)
    )
    snapshot = plane.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    project = backend.open_project_backend(project_id)
    project.indicator_catalog.sync(indicator_registry.to_manifest())
    with project.unit_of_work():
        provision_apply(config, project)
    resolved = resolve_apply_args(config, project)
    shops_loader = _shops_loader(categories)
    online = {
        "ndvi_year",
        "greenness",
        "heat_season",
        "landsat_hot_season",
        "s2_hot_season",
        "urban_heat",
    }
    loaders = [
        shops_loader if cls.__name__ == "PoiLoader" else cls
        for cls in resolved.loader_classes
        if cls.__loader_spec__.integration_role not in online  # type: ignore[attr-defined]
    ]
    params = {
        role: role_params
        for role, role_params in resolved.params_by_role.items()
        if role not in online
    }
    params["poi"] = {"feature_type_id": params["poi"]["feature_type_id"]}
    sources = {
        role: source for role, source in resolved.sources.items() if role not in online
    }
    if stops:
        loaders.append(_stops_loader(stops))
        params["gtfs"] = {
            "feature_type_id": str(project.feature_type.get_by_slug("pt_stop").id)
        }
        sources["gtfs"] = sources["poi"]
    run_slugs = _closure(*slugs)
    overrides = indicator_params_by_slug(config, run_slugs)
    serving = (
        ServingArtifactConfig(pmtiles_enabled=True, snapshots_enabled=True)
        if snapshots
        else None
    )
    try:
        with pytest.MonkeyPatch.context() as patch:
            # The tile build is not what is under test, and needs tippecanoe; the
            # snapshot is keyed by the run's generation, which the tile pass sets.
            patch.setattr(
                "ghsci.spatial.pmtiles.materialize_pmtiles", lambda **_kwargs: None
            )
            run = Orchestrator(
                global_backend=plane_progress(plane, project_id),
                project_backend=project,
                project_id=project_id,
                config_snapshot_id=snapshot.id,
                scratch_dir=tmp / "scratch",
                artifact_dir=tmp / "artifacts",
                code_version="test",
                loader_classes=loaders,
                indicator_slugs=run_slugs,
                params_by_slug=overrides,
                sources=sources,
                params_by_role=params,
                network_mode=resolved.network_mode,
                methodology=methodology,
                serving=serving,
            ).run()
    finally:
        plane.close()
    assert run.status == "succeeded"

    current = project.indicator_result.current_succeeded_sets_by_slug(
        network_mode=resolved.network_mode
    )
    return project, current, resolved.network_mode


def per_point_file(tmp: Path) -> Path:
    """The per-point file of the one generation ``run_city(snapshots=True)`` wrote
    under ``tmp``."""
    [generation] = (tmp / "artifacts" / "snapshots").iterdir()
    return generation / SAMPLE_POINT_RESULTS_NAME


def _compute(backend: Any, tmp: Path, methodology: str) -> City:
    project, current, _ = run_city(backend, tmp, methodology)

    def values(slug: str) -> dict[Any, float]:
        return dict(project.indicator_result.list_values_for_set(current[slug].id))

    def one(slug: str) -> float:
        [value] = values(slug).values()
        return value

    cells = project.feature.list_current_features(feature_type_slug="grid_cell")
    people = project.grid_layers.values("population_total")
    footprints = shapely.from_wkb([cell.geometry_wkb_hex for cell in cells])
    touching = shapely.area(shapely.intersection(footprints, REGION)) > 0
    area_rows = project.feature.list_current_features(feature_type_slug="custom_area")
    stored = [area.attributes_json or {} for area in area_rows]
    shops = project.feature.list_current_features(feature_type_slug="poi")
    shop_points = shapely.from_wkb([shop.geometry_wkb_hex for shop in shops])
    tiles = shapely.from_wkb([area.geometry_wkb_hex for area in area_rows])
    found = _network_intersection_points(
        {"network": project.feature.list_current_features(feature_type_slug="network")},
        None,
        None,
        resolve_methodology(methodology).intersection_candidates,
    )
    assert found is not None
    junctions, network_crs = found
    junction_points = shapely.points(junctions)
    region_in_crs = region_in(
        analysis_region(
            project.feature.list_current_features(feature_type_slug="region")
        ),
        network_crs,
    )
    tiles_in_crs = reproject_many(tiles, src_crs="EPSG:4326", dst_crs=network_crs)
    computed = [
        IndicatorListItem(
            slug=slug,
            name=slug,
            result_grain="custom_area",
            computation_kind=spec.computation_kind,
            value_type=spec.value_type,
            unit=spec.unit,
            execution_order=0,
            computed=True,
            result_set_id=current[slug].id,
            completed_at=current[slug].completed_at,
        )
        for slug in current
        if (spec := indicator_registry.get_spec(slug)).result_grain == "custom_area"
    ]
    return City(
        region_population=one("region_population"),
        area_population=values("area_population"),
        region_access=one(ACCESS),
        area_access=values(f"area_{ACCESS}"),
        whole_cell_population=math.fsum(
            people[cell.id] for cell, hit in zip(cells, touching, strict=True) if hit
        ),
        share_bases={
            (cell.attributes_json or {}).get("population_share_basis") for cell in cells
        },
        people_share_differs=any(
            abs(share - (attrs.get("cell_area_shares") or {}).get(cell, 0.0)) > 1e-3
            for attrs in stored
            for cell, share in (attrs.get("cell_people_shares") or {}).items()
        ),
        destinations_on_shared_edges=sum(
            int(np.count_nonzero(shapely.touches(tiles, point))) >= 2
            for point in shop_points
        ),
        destinations_on_cell_corners=sum(
            int(np.count_nonzero(shapely.touches(footprints, point))) >= 2
            for point in shop_points
        ),
        region_intersections=one("intersection_count"),
        area_intersections=values("area_intersection_count"),
        intersections_on_region_boundary=int(
            np.count_nonzero(shapely.touches(region_in_crs, junction_points))
        ),
        intersections_in_region=int(
            np.count_nonzero(shapely.covers(region_in_crs, junction_points))
        ),
        intersections_on_shared_edges=sum(
            int(np.count_nonzero(shapely.touches(tiles_in_crs, point))) >= 2
            for point in junction_points
        ),
        summary=area_summary(
            computed,
            lambda rsid: project.indicator_result.list_values_for_set(rsid),
            project.feature.list_current_features_geojson(
                feature_type_slug="custom_area"
            ),
            region_population=one("region_population"),
            methodology=methodology,
        ),
    )


@pytest.fixture(
    scope="module",
    params=[
        (backend, methodology)
        for backend in CONTRACT_BACKENDS
        for methodology in ("legacy_v0", "legacy_v4_16")
    ],
    ids=lambda param: "-".join(param),
)
def city(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, City]]:
    backend_kind, methodology = request.param
    tmp = tmp_path_factory.mktemp(f"tiled-{backend_kind}-{methodology}")
    with isolate_loaders(), open_backend(backend_kind, tmp / "backend") as backend:
        yield methodology, _compute(backend, tmp, methodology)


def _relative_gap(value: float, reference: float) -> float:
    return abs(value - reference) / abs(reference)


def test_the_fixture_reaches_the_cases_additivity_is_about(
    city: tuple[str, City],
) -> None:
    methodology, figures = city
    assert figures.share_bases == {"pixels"}
    # Legacy 4.16 shares cells by planar area: the loader stores no shares.
    assert figures.people_share_differs is (methodology == "legacy_v0")
    assert len(figures.area_population) == len(TILES)
    assert len(SHARED_POINTS) >= 6
    assert figures.destinations_on_shared_edges == len(SHARED_POINTS)
    assert figures.destinations_on_cell_corners >= 3
    assert figures.intersections_on_region_boundary >= 1
    assert figures.intersections_on_shared_edges >= 1


def test_the_areas_people_add_up_to_the_regions(city: tuple[str, City]) -> None:
    methodology, figures = city
    assert all(people > 0 for people in figures.area_population.values())
    total = math.fsum(figures.area_population.values())
    if methodology == "legacy_v0":
        assert _relative_gap(total, figures.region_population) <= REL_TOL
    else:
        # Legacy 4.16 counts the region's border cells whole and an area's by share.
        assert (
            _relative_gap(figures.region_population, figures.whole_cell_population)
            <= REL_TOL
        )
        assert _relative_gap(total, figures.region_population) > 0.01


def test_the_regions_access_is_the_areas_people_weighted_mean(
    city: tuple[str, City],
) -> None:
    methodology, figures = city
    if methodology != "legacy_v0":
        pytest.skip("additive under the GHSCI method only")
    people, access = figures.area_population, figures.area_access
    assert set(access) == set(people)
    mean = math.fsum(access[area] * people[area] for area in access) / math.fsum(
        people.values()
    )
    assert _relative_gap(mean, figures.region_access) <= REL_TOL


def test_the_areas_intersections_add_up_to_the_regions_exactly(
    city: tuple[str, City],
) -> None:
    """The region counts an intersection on its boundary, and one where areas meet
    counts in one area. Legacy GHSCI 4.16's region figure counts the grid cells
    touching it, so it is not the areas' sum."""
    methodology, figures = city
    if methodology != "legacy_v0":
        pytest.skip("the region counts whole cells under legacy GHSCI 4.16")
    assert figures.region_intersections > 0
    assert sum(figures.area_intersections.values()) == figures.region_intersections


def test_the_areas_intersections_follow_the_point_rule_under_every_method(
    city: tuple[str, City],
) -> None:
    """Areas count a junction once wherever it lies, legacy GHSCI 4.16 included: the
    sum is the number of the fixture's junctions the region covers."""
    _, figures = city
    assert figures.intersections_in_region > 0
    assert sum(figures.area_intersections.values()) == figures.intersections_in_region


def test_the_area_summary_says_whether_the_areas_add_up(
    city: tuple[str, City],
) -> None:
    methodology, figures = city
    assert figures.summary.adds_up_to_region is (methodology == "legacy_v0")
    # the tiles cover the city: legacy GHSCI 4.16 falls short of its whole border cells
    assert figures.summary.shortfall == (
        None if methodology == "legacy_v0" else "border_cells_whole"
    )
    assert not figures.summary.file_overlaps
