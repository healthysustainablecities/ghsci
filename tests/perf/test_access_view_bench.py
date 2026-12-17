"""An access view on a London-size grid (200 000 squares) answers in under a second.

``GET /access/{key}/view`` computes per request (``ghsci.indicators.access_views``):
it reads the walking distance of every square, the people and the region shares, and
for a custom-area file the areas' stored cell shares. Seeded straight at the
repositories (computing the distances is slow and not what is timed): one region,
200 000 squares in it, 50 areas of 4 000 squares, and published result sets of
``bar`` at the GHSCI method. Timed through the route, warm (the second request),
on DuckDB.

Run: ``.venv/bin/pytest -m performance tests/perf/test_access_view_bench.py -s``.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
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

pytestmark = pytest.mark.performance

SQUARES = 200_000
COLUMNS = 500
AREAS = 50
KEY = "bar"
MODE = "ghsci_pedestrian"
BUDGET_S = 1.0


def _seed(pb: Any) -> str:
    """The city; returns the area file's id."""
    now = datetime.now(UTC)
    run = ingestion_run(pb)
    source = grid_source(pb)
    region_type = pb.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    squares = pb.feature_type.upsert_feature_type(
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
    ids = [FeatureId(new_row_id()) for _ in range(SQUARES)]
    cells = [(i // COLUMNS, i % COLUMNS) for i in range(SQUARES)]
    fraction = np.where(rng.random(SQUARES) < 0.05, rng.random(SQUARES), 1.0)
    people = rng.gamma(2.0, 40.0, SQUARES)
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
                feature_type_id=squares.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run,
                valid_from=now,
            ),
            relationships=ColumnarRelationships(
                parent_ids=[region.id] * SQUARES,
                child_idx=np.arange(SQUARES),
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
    per_area = SQUARES // AREAS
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
            for a in range(AREAS)
        ]
    )
    # 10 % beyond the horizon
    distances = np.where(
        rng.random(SQUARES) < 0.1, np.nan, rng.uniform(0, 1500, SQUARES)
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
    params = {"scoring": "binary", "threshold_m": 500, "slope": 5.0}
    sets = [pb.indicator_result.get_result_set(distance_set.id)]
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


@pytest.fixture(scope="module")
def city(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[TestClient, str, str]]:
    tmp: Path = tmp_path_factory.mktemp("access-view-bench")
    project_id = ProjectId(uuid4())
    plane = SqliteControlPlane(tmp / "control.sqlite")
    try:
        with open_backend("duckdb", tmp / "backend") as backend:
            config = make_project_config(codename=f"bench-{str(project_id)[-12:]}")
            backend.project_anchor.ensure(
                seed_project(plane.project_config, project_id, config)
            )
            snapshot = plane.project_config.create_snapshot(
                project_id, config, source="api", code_version="test"
            )
            publish_data_preparation(
                plane, str(project_id), config_snapshot_id=str(snapshot.id)
            )
            pb = backend.open_project_backend(project_id)
            pb.indicator_catalog.sync(indicator_registry.to_manifest())
            started = time.perf_counter()
            file_id = _seed(pb)
            print(f"\nseeded {SQUARES} squares in {time.perf_counter() - started:.1f}s")
            yield (
                TestClient(create_app(backend, control_plane=plane)),
                str(project_id),
                file_id,
            )
    finally:
        plane.close()


@pytest.mark.parametrize("unit", ["region", "area"])
@pytest.mark.parametrize("statistic", ["share_within", "median_distance"])
def test_a_view_of_a_london_size_grid_answers_within_a_second(
    city: tuple[TestClient, str, str], unit: str, statistic: str
) -> None:
    client, project_id, file_id = city
    params = {
        "unit": "region" if unit == "region" else f"area:{file_id}",
        "threshold_m": 800,
        "statistic": statistic,
    }
    timings = []
    for _ in range(3):
        started = time.perf_counter()
        response = client.get(
            f"/api/v1/projects/{project_id}/access/{KEY}/view", params=params
        )
        timings.append(time.perf_counter() - started)
        assert response.status_code == 200, response.text
    body = response.json()
    assert body["exploratory"] is True
    assert len(body["groups"]) == (1 if unit == "region" else AREAS)
    print(f"\n{unit} {statistic}: " + ", ".join(f"{t:.3f}s" for t in timings))
    assert min(timings[1:]) < BUDGET_S
