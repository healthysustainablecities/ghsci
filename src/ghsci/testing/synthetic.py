"""Synthetic city seeder for the indicator benchmark suite.

Per ``docs/architecture/BENCHMARKS.md``: indicator benchmarks need a
realistic backend state without paying the cost of running the actual
loader chain (OSM extract, OSMnx network build, accessibility Dijkstra,
~15 min on Las Palmas scale). This module synthesises the canonical
state — features, observations, relationships, the walkability
benchmark — that every indicator's input declarations resolve against.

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
from typing import Any, Literal
from uuid import uuid4

from ghsci.indicators.builtins.walkability_benchmark import (
    bootstrap_walkability_benchmark,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    RunId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite

Scale = Literal["small", "medium", "large"]

_SCALE_CELLS: dict[Scale, int] = {
    "small": 200,
    "medium": 5_000,
    "large": 50_000,
}

_SAMPLE_POINTS_PER_CELL = 6
"""Six sample points per cell mirrors the legacy GHSCI v0 default for
30 m spacing on a typical 100 m × 100 m grid cell."""

# Distance-observation attribute keys that the AccessibilityLoader
# would emit and that Family-1 access-score indicators read. Keep in
# lockstep with ``DESTINATION_CATEGORIES`` in
# ``ghsci.loaders.builtins.accessibility``.
_DISTANCE_KEYS: tuple[str, ...] = (
    "distance_to_nearest_fresh_food_market_m",
    "distance_to_nearest_convenience_m",
    "distance_to_nearest_public_transport_osm_m",
    "distance_to_nearest_public_open_space_any_m",
    "distance_to_nearest_public_open_space_large_m",
    "distance_to_nearest_pt_stop_m",
    "distance_to_nearest_pt_stop_with_headway_le_30min_m",
    "distance_to_nearest_pt_stop_with_headway_le_20min_m",
)

# Density-observation attribute keys (Family-2 inputs, also consumed
# by the walkability composites via Family-2-gc aggregation).
_DENSITY_KEYS: tuple[str, ...] = (
    "population_within_1000m_network_per_sqkm",
    "intersection_density_within_1000m_network_per_sqkm",
)


def seed_synthetic_city(
    project_backend: Any,
    *,
    scale: Scale = "small",
    config_snapshot_id: ConfigSnapshotId,
    seed: int = 42,
) -> dict[str, int]:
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
    7. Write population observations on grid_cells.
    8. Write 8 distance + 2 density observations per sample_point.
    9. Bootstrap the Layer A walkability benchmark feature + obs.

    Returns a counts dict so callers can attach the dataset
    dimensions to benchmark metadata.
    """
    rng = random.Random(seed)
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
        orchestrator_run_id=RunId(uuid4()),
        transformation_step="derive",
        code_version="v1",
        idempotency_key=f"synthetic_bench_{scale}_{seed}",
        source_content_sha256=None,
        parameters_json={"scale": scale, "seed": seed},
        config_snapshot_id=config_snapshot_id,
    )

    # 4. Region (1°×1° box, equator-anchored to keep math simple) ---
    region_wkb = _polygon_wkb_hex(0.0, 0.0, 1.0, 1.0)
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
    grid_side = max(1, math.isqrt(n_cells))
    cell_size = 1.0 / grid_side
    cell_feats: list[Any] = []
    cell_batch = []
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
            sp_id = FeatureId(uuid4())
            sp_ids.append(sp_id)
            sp_batch.append(
                FeatureWrite(
                    id=sp_id,
                    feature_type_id=sp_ft.id,
                    type_slug="sample_point",
                    source_id=src.id,
                    ingestion_run_id=run.id,
                    geometry_wkb_hex=_point_wkb_hex(px, py),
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

    # 7. Population observations on grid_cells.
    pop_obs = [
        ObservationWrite(
            feature_id=cell.id,
            source_id=src.id,
            ingestion_run_id=run.id,
            attribute_key="population_total",
            value_type="numeric",
            value_numeric=float(rng.randint(50, 5000)),
            unit="people",
            quality_flag="ok",
            valid_from=now,
        )
        for cell in cell_feats
    ]
    pb.observation.bulk_upsert_current_observations(pop_obs)

    # 8. Distance + density observations on sample_points.
    sp_obs: list[ObservationWrite] = []
    for sp_id in sp_ids:
        for key in _DISTANCE_KEYS:
            sp_obs.append(
                ObservationWrite(
                    feature_id=sp_id,
                    source_id=src.id,
                    ingestion_run_id=run.id,
                    attribute_key=key,
                    value_type="numeric",
                    value_numeric=float(rng.uniform(50, 1500)),
                    unit="m",
                    quality_flag="ok",
                    valid_from=now,
                )
            )
        for key in _DENSITY_KEYS:
            unit = (
                "people_per_sqkm" if "population" in key else "intersections_per_sqkm"
            )
            sp_obs.append(
                ObservationWrite(
                    feature_id=sp_id,
                    source_id=src.id,
                    ingestion_run_id=run.id,
                    attribute_key=key,
                    value_type="numeric",
                    value_numeric=float(rng.uniform(0, 20_000)),
                    unit=unit,
                    quality_flag="ok",
                    valid_from=now,
                )
            )
    # Bulk-write in chunks of 10k to keep adapter buffers happy.
    for chunk_start in range(0, len(sp_obs), 10_000):
        pb.observation.bulk_upsert_current_observations(
            sp_obs[chunk_start : chunk_start + 10_000]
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
        "population_observations": len(pop_obs),
        "sample_point_observations": len(sp_obs),
        "spatial_containment_relationships": len(rels_batch),
    }


# ---------------------------------------------------------------------
# WKB helpers — minimal hand-rolled binary WKB so we don't pull in
# shapely just to encode axis-aligned boxes + points. Format per
# OGC SFA 1.2.1 (little-endian, geometry type 1=Point, 3=Polygon).
# ---------------------------------------------------------------------


def _point_wkb_hex(x: float, y: float) -> str:
    import struct

    return (
        struct.pack("<BI", 1, 1).hex().upper() + struct.pack("<dd", x, y).hex().upper()
    )


def _polygon_wkb_hex(x0: float, y0: float, x1: float, y1: float) -> str:
    import struct

    # Single exterior ring, 5 points (closing).
    body = struct.pack("<BI", 1, 3)  # byte order + geometry type
    body += struct.pack("<I", 1)  # num rings
    body += struct.pack("<I", 5)  # num points in ring
    for px, py in [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]:
        body += struct.pack("<dd", px, py)
    return body.hex().upper()


__all__ = ["Scale", "seed_synthetic_city"]
