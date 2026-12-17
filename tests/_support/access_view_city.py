"""A grid seeded straight at the repositories with ``bar``'s published access
result sets, behind the API: for the access view's route tests and benchmark,
which need a published result, not the slow run that computes one."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import shapely
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins.custom_areas import area_slug
from ghsci.indicators.builtins.destinations import (
    access_share_slug,
    grid_access_slug,
    grid_distance_slug,
)
from ghsci.loaders.builtins._custom_area_shares import CELL_PEOPLE_SHARES_ATTRIBUTE
from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
    ColumnarRelationships,
)
from ghsci.storage.ids import FeatureId, ProjectId, new_row_id
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from tests._support.backends import ingestion_run, open_backend
from tests._support.control_plane import seed_project
from tests._support.grid import LATTICE, grid_source, layer_write
from tests._support.indicator_results import complete_on_grid, open_set, publish
from tests._support.workflow_plane import publish_data_preparation

KEY = "bar"
MODE = "ghsci_pedestrian"


@dataclass(frozen=True)
class AccessCity:
    client: TestClient
    project_id: str
    file_id: str
    plane: SqliteControlPlane
    project: Any
    snapshot_id: str

    def publish_data_preparation(self, generation: int = 1) -> None:
        """Data preparation ``generation`` of the same snapshot becomes the
        published one."""
        publish_data_preparation(
            self.plane,
            self.project_id,
            config_snapshot_id=self.snapshot_id,
            generation=generation,
        )


@contextmanager
def access_city(tmp: Path, **seed: Any) -> Iterator[AccessCity]:
    """The seeded city (``seed_access_city``'s keywords) behind the API, on DuckDB,
    with one data preparation published."""
    project_id = ProjectId(uuid4())
    plane = SqliteControlPlane(tmp / "control.sqlite")
    try:
        with open_backend("duckdb", tmp / "backend") as backend:
            config = make_project_config(codename=f"view-{str(project_id)[-12:]}")
            backend.project_anchor.ensure(
                seed_project(plane.project_config, project_id, config)
            )
            snapshot = plane.project_config.create_snapshot(
                project_id, config, source="api", code_version="test"
            )
            pb = backend.open_project_backend(project_id)
            pb.indicator_catalog.sync(indicator_registry.to_manifest())
            file_id = seed_access_city(pb, **seed)
            city = AccessCity(
                TestClient(create_app(backend, control_plane=plane)),
                str(project_id),
                file_id,
                plane,
                pb,
                str(snapshot.id),
            )
            city.publish_data_preparation()
            yield city
    finally:
        plane.close()


def seed_access_city(
    pb: Any, *, squares: int, columns: int, areas: int, distance: bool = True
) -> str:
    """One region of ``squares`` squares in rows of ``columns``, ``areas`` areas of
    equal runs of squares, and the published result sets of ``bar`` at the GHSCI
    method (``distance=False``: all but its walking distance). Returns the area
    file's id."""
    now = datetime.now(UTC)
    run = ingestion_run(pb)
    source = grid_source(pb)
    region_type = pb.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    grid_type = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid cell",
        geometry_family="polygon",
        parent_type_slug="region",
    )
    [region] = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_type.id,
                type_slug="region",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=shapely.box(0, 0, 1, 1).wkb_hex,
                name="City",
                source_record_ref="region",
                valid_from=now,
            )
        ]
    )
    rng = np.random.default_rng(1)
    ids = [FeatureId(new_row_id()) for _ in range(squares)]
    cells = [(i // columns, i % columns) for i in range(squares)]
    fraction = np.where(rng.random(squares) < 0.05, rng.random(squares), 1.0)
    people = rng.gamma(2.0, 40.0, squares)
    pb.apply_curated_write_batch(
        ColumnarCuratedBatch(
            features=ColumnarFeatures(
                ids=ids,
                geometry_wkb=[
                    shapely.to_wkb(
                        shapely.box(
                            c * 1e-3, -r * 1e-3, (c + 1) * 1e-3, -(r - 1) * 1e-3
                        )
                    )
                    for r, c in cells
                ],
                source_record_ref=[f"mr_{r}_{c}" for r, c in cells],
                attributes_json=[
                    {"row": r, "col": c, "analysis_region_overlap_fraction": float(f)}
                    for (r, c), f in zip(cells, fraction, strict=True)
                ],
                feature_type_id=grid_type.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run,
                valid_from=now,
            ),
            relationships=ColumnarRelationships(
                parent_ids=[region.id] * squares,
                child_idx=np.arange(squares),
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=now,
            ),
            lattice=LATTICE,
            grid_layers=[
                layer_write(pb, "population_total", dict(zip(ids, people, strict=True)))
            ],
        )
    )
    stored = [
        row.id
        for row in pb.feature.list_current_features(feature_type_slug="grid_cell")
    ]
    area_type = pb.feature_type.upsert_feature_type(
        type_slug="custom_area", name="Custom area", geometry_family="polygon"
    )
    per_area = squares // areas
    pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=area_type.id,
                type_slug="custom_area",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=shapely.box(0, 0, 1, 1).wkb_hex,
                name=f"Area {a}",
                source_record_ref=f"area_{a}",
                attributes_json={
                    CELL_PEOPLE_SHARES_ATTRIBUTE: {
                        str(fid): 1.0
                        for fid in stored[a * per_area : (a + 1) * per_area]
                    }
                },
                valid_from=now,
            )
            for a in range(areas)
        ]
    )
    sets = []
    if distance:
        # 10 % beyond the horizon
        distances = np.where(
            rng.random(squares) < 0.1, np.nan, rng.uniform(0, 1500, squares)
        )
        distance_set = open_set(
            pb,
            grid_distance_slug(KEY),
            network_mode=MODE,
            parameters_json={"accessibility_distance_m": 1500.0},
        )
        complete_on_grid(
            pb,
            distance_set.id,
            {
                fid: None if np.isnan(d) else float(d)
                for fid, d in zip(stored, distances, strict=True)
            },
        )
        sets.append(pb.indicator_result.get_result_set(distance_set.id))
    params = {"scoring": "binary", "threshold_m": 500, "slope": 5.0}
    for slug, parameters in (
        (grid_access_slug(KEY), params),
        (access_share_slug(KEY), {}),
        (area_slug(access_share_slug(KEY)), {}),
    ):
        rs = open_set(pb, slug, network_mode=MODE, parameters_json=parameters)
        sets.append(
            pb.indicator_result.complete_result_set(
                rs.id, status="succeeded", completed_at=datetime.now(UTC)
            )
        )
    publish(pb, *sets)
    return str(source.id)
