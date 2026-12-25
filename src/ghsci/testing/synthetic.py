"""Synthetic city seeder for the indicator benchmark suite.

Per ``docs/architecture/BENCHMARKS.md``: indicator benchmarks need a
realistic backend state without paying the cost of running the actual
loader chain (OSM extract from Geofabrik, the full OSMnx network build,
~15 min on Las Palmas scale). This module synthesises the canonical
state — features, observations, relationships, a small synthetic
pedestrian network, and the walkability benchmark — that every
indicator's input declarations resolve against.

Because the accessibility metrics are now scalar ``direct`` indicators
(the multi-source Dijkstra distances + neighbourhood densities), the seed
includes a **synthetic routable network** (a grid lattice over the region,
written as GeoParquet + a ``network`` sentinel feature) plus scattered
``poi`` / ``open_space`` / ``pt_stop`` destinations, so the accessibility
producer indicators run real Dijkstra/density math against it and the
downstream Family-1/2/3/4/5 composites benchmark against real upstream
rows. The graph is geometrically plausible but not semantically meaningful
(benchmark footprint, not value correctness).

The synthetic data is **geometrically plausible** (cells tile a square
bbox, sample points scatter inside each cell, distances are random but
bounded) but **not semantically meaningful** — there is no city named
"synthetic-bench-001" and the numbers won't match Las Palmas. The
benchmark only cares about computational footprint, not value
correctness.

Scaling knobs (via the ``scale`` argument):

- ``small``  : 200 grid cells, ~1.2k sample points  — ~5s seed; default
- ``medium`` : 5 000 grid cells, ~30k sample points — ~30s seed; ≈ Las Palmas
- ``large``  : 50 000 grid cells, ~300k sample points — ~5m seed; stress

The function is in ``src/`` rather than ``tests/`` because it is also
useful for ad-hoc developer probes and future load tests; an
importable module path makes test discovery + reuse easier than
sticking it under a conftest.
"""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np

from ghsci.indicators.builtins.walkability_benchmark import (
    bootstrap_walkability_benchmark,
)
from ghsci.spatial.lattice import Lattice
from ghsci.storage.grid_layers import GridLayerWrite
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    RunId,
    new_row_id,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite

Scale = Literal["small", "medium", "large"]

_SCALE_CELLS: dict[Scale, int] = {
    "small": 200,
    "medium": 5_000,
    "large": 50_000,
}

_SAMPLE_POINTS_PER_CELL = 6
"""Six sample points per cell mirrors the legacy GHSCI v0 default for
30 m spacing on a typical 100 m × 100 m grid cell."""

# Fraction of grid cells that receive a destination feature of each kind.
# The accessibility producer indicators (sp_distance_*_m) compute distances
# to these; a sparse scatter keeps the Dijkstra meaningful without bloating
# the seed.
_DEST_FRACTION = 0.1


def seed_synthetic_city(
    project_backend: Any,
    *,
    scale: Scale = "small",
    config_snapshot_id: ConfigSnapshotId,
    seed: int = 42,
) -> dict[str, int | str]:
    """Populate a project backend with synthetic city data for the
    indicator benchmark suite.

    Steps (single ``ingestion_run`` to keep lineage consistent):

    1. Upsert feature types: region, grid_cell, sample_point.
    2. Register a synthetic data source.
    3. Insert one region polygon (1° × 1° box near the equator).
    4. Insert ``n_cells`` grid_cell polygons tiling the region.
    5. Insert ``_SAMPLE_POINTS_PER_CELL × n_cells`` sample_point
       features, scattered inside their parent cells.
    6. Write ``spatial_containment`` relationships
       (sample_point.child → grid_cell.parent).
    7. Store the population of the grid cells as a grid layer.
    8. Seed a synthetic routable network (grid lattice → GeoParquet +
       ``network`` sentinel) and scatter ``poi`` / ``open_space`` /
       ``pt_stop`` destinations, so the accessibility producer indicators
       run real Dijkstra/density against them.
    9. Bootstrap the Layer A walkability benchmark feature + obs.

    Returns a counts dict so callers can attach the dataset
    dimensions to benchmark metadata.
    """
    rng = random.Random(seed)  # noqa: S311 - seeded fixture data, not a secret
    n_cells = _SCALE_CELLS[scale]
    now = datetime.now(UTC)

    pb = project_backend

    # 1. Feature types ----------------------------------------------
    region_ft = pb.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    grid_ft = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
        # Required for Family-5 (city roll-up) grouping: pop_* indicators
        # group grid_cell results under the region parent.
        parent_type_slug="region",
    )
    sp_ft = pb.feature_type.upsert_feature_type(
        type_slug="sample_point",
        name="Sample Point",
        geometry_family="point",
        # parent_type_slug is required so the worker can perform direct
        # containment grouping (sample_point → grid_cell). Without it,
        # Family-2-gc / Family-4 grid aggregations error with
        # "transitive grouping is not supported".
        parent_type_slug="grid_cell",
    )
    # Feature types the accessibility producer indicators read via FeatureInput.
    network_ft = pb.feature_type.upsert_feature_type(
        type_slug="network", name="Pedestrian Network", geometry_family="polygon"
    )
    poi_ft = pb.feature_type.upsert_feature_type(
        type_slug="poi", name="Point of Interest", geometry_family="point"
    )
    open_space_ft = pb.feature_type.upsert_feature_type(
        type_slug="open_space", name="Public Open Space", geometry_family="polygon"
    )
    pt_stop_ft = pb.feature_type.upsert_feature_type(
        type_slug="pt_stop", name="Public Transit Stop", geometry_family="point"
    )

    # 2. Data source ------------------------------------------------
    src = pb.source_catalog.register_or_get_source(
        slot_name="synthetic_bench",
        provider="synthetic",
        storage_type="vector",
        integration_role="custom",
        loader="synthetic_bench",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Synthetic benchmark dataset",
            "attribution": "ghsci.testing.synthetic",
            "license": "CC0-1.0",
            "citations": ["ghsci.testing.synthetic"],
        },
    )

    # 3. Ingestion run (single run hosts every write so lineage is
    #    coherent and the benchmarks don't need a per-call run id).
    run = pb.ingestion_run.start_ingestion_run(
        source_id=src.id,
        orchestrator="synthetic_bench",
        phase_run_id=RunId(new_row_id()),
        transformation_step="derive",
        code_version="v1",
        idempotency_key=f"synthetic_bench_{scale}_{seed}",
        source_content_sha256=None,
        parameters_json={"scale": scale, "seed": seed},
        config_snapshot_id=config_snapshot_id,
    )

    # 4. Region: a square of ``grid_side`` cells of ``_SYNTH_EDGE_M`` metres, its
    #    corner at (0°, 0°), so distances in the network's CRS are real metres.
    grid_side = max(1, math.isqrt(n_cells))
    cell_size = _SYNTH_EDGE_M / _M_PER_DEGREE
    extent = grid_side * cell_size
    region_wkb = _polygon_wkb_hex(0.0, 0.0, extent, extent)
    [region_feat] = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_ft.id,
                type_slug="region",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=region_wkb,
                source_record_ref="synth_region",
                valid_from=now,
            )
        ]
    )

    # 5. Grid cells — tile the region into a sqrt(n)×sqrt(n) lattice.
    cell_feats: list[Any] = []
    cell_batch: list[FeatureWrite] = []
    for i in range(grid_side):
        for j in range(grid_side):
            if len(cell_batch) >= n_cells:
                break
            x0 = i * cell_size
            y0 = j * cell_size
            cell_batch.append(
                FeatureWrite(
                    feature_type_id=grid_ft.id,
                    type_slug="grid_cell",
                    source_id=src.id,
                    ingestion_run_id=run.id,
                    geometry_wkb_hex=_polygon_wkb_hex(
                        x0, y0, x0 + cell_size, y0 + cell_size
                    ),
                    source_record_ref=f"synth_cell_{i}_{j}",
                    # The synthetic lattice tiles the analysis region exactly: every
                    # cell is wholly internal. Production population rollups require
                    # this explicit multiplier and correctly refuse to guess when it is
                    # absent; benchmark fixtures must exercise the same contract.
                    attributes_json={
                        "acquisition_region_overlap_fraction": 1.0,
                        "analysis_region_overlap_fraction": 1.0,
                        "analysis_region_planar_fraction": 1.0,
                        # The cell's place in the grid, rows from the north.
                        "row": grid_side - 1 - j,
                        "col": i,
                    },
                    valid_from=now,
                )
            )
    cell_feats = pb.feature.bulk_insert_features(cell_batch)
    n_cells_actual = len(cell_feats)

    # 5b. grid_cell → region containment (Family-5 grouping support).
    cell_region_rels = [
        RelationshipWrite(
            parent_feature_id=region_feat.id,
            child_feature_id=cell.id,
            relationship_kind="spatial_containment",
            derived_from_ingestion_run_id=run.id,
            valid_from=now,
        )
        for cell in cell_feats
    ]
    pb.feature_relationship.bulk_upsert_current_relationships(cell_region_rels)

    # 6. Sample points — scatter inside each parent cell.
    sp_batch: list[FeatureWrite] = []
    rels_batch: list[RelationshipWrite] = []
    sp_ids: list[FeatureId] = []
    for cell in cell_feats:
        # Recover the cell's bounding box from its source_record_ref
        # rather than parsing WKB — faster + sufficient for synthetic.
        # parts[2] = i, parts[3] = j
        _, _, i_str, j_str = cell.source_record_ref.split("_")
        i, j = int(i_str), int(j_str)
        x0 = i * cell_size
        y0 = j * cell_size
        for k in range(_SAMPLE_POINTS_PER_CELL):
            px = x0 + rng.random() * cell_size
            py = y0 + rng.random() * cell_size
            sp_id = FeatureId(new_row_id())
            sp_ids.append(sp_id)
            sp_batch.append(
                FeatureWrite(
                    id=sp_id,
                    feature_type_id=sp_ft.id,
                    type_slug="sample_point",
                    source_id=src.id,
                    ingestion_run_id=run.id,
                    # Sample points are stored in the network's CRS.
                    geometry_wkb_hex=_point_wkb_hex(*_to_network_crs(px, py)),
                    source_record_ref=f"synth_sp_{cell.id}_{k}",
                    valid_from=now,
                )
            )
            rels_batch.append(
                RelationshipWrite(
                    parent_feature_id=cell.id,
                    child_feature_id=sp_id,
                    relationship_kind="spatial_containment",
                    derived_from_ingestion_run_id=run.id,
                    valid_from=now,
                )
            )
    pb.feature.bulk_insert_features(sp_batch)
    pb.feature_relationship.bulk_upsert_current_relationships(rels_batch)

    # 7. The grid's record, and its population as a layer.
    pb.grid_layers.record_grid(
        Lattice("EPSG:4326", (cell_size, 0.0, 0.0, 0.0, -cell_size, extent))
    )
    pb.grid_layers.put(
        GridLayerWrite(
            attribute_key="population_total",
            unit="people",
            lineage_json={},
            source_id=src.id,
            ingestion_run_id=run.id,
            feature_ids=[cell.id for cell in cell_feats],
            values=np.array([float(rng.randint(50, 5000)) for _ in cell_feats]),
        )
    )

    # 8. Synthetic network sentinel + destinations. The accessibility
    #    producer indicators (sp_distance_*_m, sp_local_nh_avg_*) read these
    #    via FeatureInput and run real Dijkstra/density against them, so the
    #    whole Family-1/2/3/4/5 chain benchmarks against real upstream rows.
    network_feat = _seed_synthetic_network(
        pb,
        feature_type_id=network_ft.id,
        source_id=src.id,
        ingestion_run_id=run.id,
        grid_side=grid_side,
        cell_size=cell_size,
        now=now,
    )
    n_destinations = _seed_destinations(
        pb,
        cell_feats=cell_feats,
        cell_size=cell_size,
        source_id=src.id,
        ingestion_run_id=run.id,
        poi_type_id=poi_ft.id,
        open_space_type_id=open_space_ft.id,
        pt_stop_type_id=pt_stop_ft.id,
        rng=rng,
        now=now,
    )

    # 9. Walkability benchmark (idempotent; same source row + 6 obs
    #    rows every call — values are constants per the bundled
    #    reference, no synthesis required).
    bootstrap_walkability_benchmark(pb)

    pb.ingestion_run.complete_ingestion_run(
        run.id, status="succeeded", completed_at=datetime.now(UTC)
    )

    return {
        "scale": scale,
        "grid_cells": n_cells_actual,
        "sample_points": len(sp_ids),
        "population_values": n_cells_actual,
        "network_nodes": int(network_feat.attributes_json["n_nodes"]),
        "destinations": n_destinations,
        "spatial_containment_relationships": len(rels_batch),
    }


# ---------------------------------------------------------------------
# WKB helpers — shapely's writer, not hand-packed structs: shapely is a
# core dependency already, and hand-rolled binary encoding in a public
# test surface is exactly where a byte-order bug would live.
# ---------------------------------------------------------------------


def _point_wkb_hex(x: float, y: float) -> str:
    import shapely.wkb
    from shapely.geometry import Point

    return shapely.wkb.dumps(Point(x, y), hex=True)


def _polygon_wkb_hex(x0: float, y0: float, x1: float, y1: float) -> str:
    import shapely.wkb
    from shapely.geometry import box

    return shapely.wkb.dumps(box(x0, y0, x1, y1), hex=True)


# ---------------------------------------------------------------------
# Synthetic network + destinations for the accessibility producers.
# ---------------------------------------------------------------------

# Synthetic CRS: the seed lays everything out in the unit square [0,1] and
# treats it as a planar metric space. Edge weights use a fixed realistic
# pedestrian segment length (decoupled from the huge synthetic geographic
# scale) so the 2000 m search limit / 1000 m cutoffs reach a realistic
# neighbourhood — the Dijkstra does representative work. Distances aren't semantically
# meaningful — the benchmark measures compute footprint, not value parity.
_SYNTH_CRS = "EPSG:32631"  # UTM 31N: the zone of the region's corner at (0°, 0°)
_SYNTH_EDGE_M = 100.0  # street-segment length per lattice edge, and the cell's side
_M_PER_DEGREE = 111_319.49  # one degree of longitude at the equator (WGS 84)


def _to_network_crs(lon: float, lat: float) -> tuple[float, float]:
    from ghsci.spatial.geo import transformer

    x, y = transformer("EPSG:4326", _SYNTH_CRS).transform(lon, lat)
    return float(x), float(y)


def _seed_synthetic_network(
    pb: Any,
    *,
    feature_type_id: Any,
    source_id: Any,
    ingestion_run_id: Any,
    grid_side: int,
    cell_size: float,
    now: datetime,
) -> Any:
    """Build a grid-lattice pedestrian network over the region, persist it as
    GeoParquet (the NetworkLoader artifact contract), and insert a single
    ``network`` sentinel feature pointing at it. The accessibility producer
    indicators rebuild the routable graph from this sentinel exactly as they
    would from a real NetworkLoader run."""
    import hashlib
    import tempfile

    import networkx as nx

    from ghsci.testing.network_graph import write_network_parquet

    graph: Any = nx.MultiDiGraph()
    graph.graph["crs"] = _SYNTH_CRS

    def _nid(i: int, j: int) -> int:
        return i * (grid_side + 1) + j

    for i in range(grid_side + 1):
        for j in range(grid_side + 1):
            x, y = _to_network_crs(i * cell_size, j * cell_size)
            graph.add_node(_nid(i, j), x=x, y=y)
    for i in range(grid_side + 1):
        for j in range(grid_side + 1):
            if i + 1 <= grid_side:
                graph.add_edge(_nid(i, j), _nid(i + 1, j), length=_SYNTH_EDGE_M)
            if j + 1 <= grid_side:
                graph.add_edge(_nid(i, j), _nid(i, j + 1), length=_SYNTH_EDGE_M)

    # Persist to a temp dir the sentinel points at (the benchmark session reads
    # it back for every producer). Registered for cleanup at interpreter exit so
    # repeated seed calls in one process don't leak temp dirs.
    import atexit
    import shutil

    art_dir = Path(tempfile.mkdtemp(prefix="synthetic_network_"))
    atexit.register(shutil.rmtree, art_dir, ignore_errors=True)
    nodes_path = art_dir / "nodes.parquet"
    edges_path = art_dir / "edges.parquet"
    write_network_parquet(graph, nodes_path, edges_path)
    artifact_sha256 = hashlib.sha256(
        nodes_path.read_bytes() + edges_path.read_bytes()
    ).hexdigest()

    [sentinel] = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=feature_type_id,
                type_slug="network",
                source_id=source_id,
                ingestion_run_id=ingestion_run_id,
                geometry_wkb_hex=_polygon_wkb_hex(
                    0.0, 0.0, grid_side * cell_size, grid_side * cell_size
                ),
                source_record_ref="synth_network",
                attributes_json={
                    "nodes_path": str(nodes_path),
                    "edges_path": str(edges_path),
                    "target_crs": _SYNTH_CRS,
                    "artifact_sha256": artifact_sha256,
                    "n_nodes": graph.number_of_nodes(),
                    "n_edges": graph.number_of_edges(),
                },
                valid_from=now,
            )
        ]
    )
    return sentinel


# POI category cycle (matches the producer predicate criteria).
_POI_CATEGORIES = ("fresh_food_market", "convenience", "pt_any")
# pt_stop headway cycle: covers ≤20, ≤30, and >30 so all three GTFS distance
# producers have both matching and non-matching destinations.
_PT_HEADWAYS = (15.0, 25.0, 45.0)


def _seed_destinations(
    pb: Any,
    *,
    cell_feats: list[Any],
    cell_size: float,
    source_id: Any,
    ingestion_run_id: Any,
    poi_type_id: Any,
    open_space_type_id: Any,
    pt_stop_type_id: Any,
    rng: random.Random,
    now: datetime,
) -> int:
    """Scatter ``poi`` / ``open_space`` / ``pt_stop`` destination features over
    a fraction of cells, with the attribute keys the producer predicates filter
    on (``category_id``, ``area_ha``, ``headway_min``)."""
    dests: list[FeatureWrite] = []
    for idx, cell in enumerate(cell_feats):
        if rng.random() > _DEST_FRACTION:
            continue
        _, _, i_str, j_str = cell.source_record_ref.split("_")
        i, j = int(i_str), int(j_str)
        cx = (i + 0.5) * cell_size
        cy = (j + 0.5) * cell_size
        dests.append(
            FeatureWrite(
                feature_type_id=poi_type_id,
                type_slug="poi",
                source_id=source_id,
                ingestion_run_id=ingestion_run_id,
                geometry_wkb_hex=_point_wkb_hex(cx, cy),
                source_record_ref=f"synth_poi_{idx}",
                attributes_json={"category_id": _POI_CATEGORIES[idx % 3]},
                valid_from=now,
            )
        )
        # Half the open spaces clear the 1.5 ha "large" threshold.
        area_ha = 2.0 if idx % 2 == 0 else 0.5
        dests.append(
            FeatureWrite(
                feature_type_id=open_space_type_id,
                type_slug="open_space",
                source_id=source_id,
                ingestion_run_id=ingestion_run_id,
                geometry_wkb_hex=_polygon_wkb_hex(
                    cx, cy, cx + cell_size * 0.2, cy + cell_size * 0.2
                ),
                source_record_ref=f"synth_os_{idx}",
                attributes_json={"area_ha": area_ha},
                valid_from=now,
            )
        )
        dests.append(
            FeatureWrite(
                feature_type_id=pt_stop_type_id,
                type_slug="pt_stop",
                source_id=source_id,
                ingestion_run_id=ingestion_run_id,
                geometry_wkb_hex=_point_wkb_hex(cx, cy),
                source_record_ref=f"synth_pt_{idx}",
                attributes_json={"headway_min": _PT_HEADWAYS[idx % 3]},
                valid_from=now,
            )
        )
    if dests:
        pb.feature.bulk_insert_features(dests)
    return len(dests)


__all__ = ["Scale", "seed_synthetic_city"]
