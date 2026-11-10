"""Tier 4 — the destination summaries through the indicator worker, end to end.

The region and the three cells of ``test_city_weights_worker`` (one 2° square, the cells
A, B, C holding 100, 200 and 300 people, B half inside), plus a network sentinel and
destination points: three restaurants and a cafe inside the square, a restaurant outside
it. Every registered summary must resolve its real inputs (the destination points'
``category_id`` column, the region rows, the network's CRS, the city's area and
population results) on the baseline (SQL) and the scenario (Python) path alike.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely
from shapely.geometry import Point

from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.storage.ids import ConfigSnapshotId, IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.duckdb_backend import duckdb_backend
from tests.integration.test_city_weights_worker import _SQUARE_WKB, _seed

pytestmark = pytest.mark.integration

_POIS = (
    (0.5, 0.5, "restaurant"),
    (1.0, 1.0, "restaurant"),
    (1.5, 1.5, "restaurant"),
    (1.0, 1.5, "cafe"),
    (3.0, 3.0, "restaurant"),  # outside the region and every cell
)


def _seed_network_and_destinations(backend: Any) -> None:
    src = backend.source_catalog.register_or_get_source(
        slot_name="osm",
        provider="x",
        storage_type="vector",
        integration_role="osm",
        loader="x",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    run = IngestionRunId(uuid4())
    network_type = backend.feature_type.upsert_feature_type(
        type_slug="network", name="Network", geometry_family="polygon"
    )
    poi_type = backend.feature_type.upsert_feature_type(
        type_slug="poi", name="POI", geometry_family="point"
    )
    backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=network_type.id,
                type_slug="network",
                source_id=src.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_SQUARE_WKB,
                source_record_ref="network",
                attributes_json={"target_crs": "EPSG:3857"},
                valid_from=datetime.now(UTC),
            ),
            *(
                FeatureWrite(
                    feature_type_id=poi_type.id,
                    type_slug="poi",
                    source_id=src.id,
                    ingestion_run_id=run,
                    geometry_wkb_hex=shapely.to_wkb(Point(x, y), hex=True),
                    source_record_ref=f"node/{i}",
                    attributes_json={"category_id": category},
                    valid_from=datetime.now(UTC),
                )
                for i, (x, y, category) in enumerate(_POIS)
            ),
        ]
    )


@pytest.mark.parametrize(
    "scenario", [False, True], ids=["baseline_sql", "scenario_python"]
)
@pytest.mark.parametrize(
    ("methodology", "population"), [("legacy_v0", 500.0), ("legacy_v4_16", 600.0)]
)
def test_every_summary_resolves_its_real_inputs(
    tmp_path: Path, methodology: str, population: float, scenario: bool
) -> None:
    with duckdb_backend(tmp_path) as root:
        project_id, snapshot_id = ProjectId(uuid4()), ConfigSnapshotId(uuid4())
        backend = root.open_project_backend(project_id)
        region = _seed(backend)
        _seed_network_and_destinations(backend)
        backend.indicator_catalog.sync(indicator_registry.to_manifest())
        scenario_id = (
            backend.scenario.create_scenario(
                project_id=project_id, name="overlay", config_snapshot_id=snapshot_id
            )
            if scenario
            else None
        )
        worker = IndicatorWorker(
            project_backend=backend,
            project_id=project_id,
            config_snapshot_id=snapshot_id,
            registry=indicator_registry,
            scratch_dir=tmp_path,
        )

        def run(slug: str) -> dict[Any, float]:
            rs = worker.run_indicator(
                slug, scenario_id=scenario_id, methodology=methodology
            )
            return {
                r.feature_id: r.value_numeric
                for r in backend.indicator_result.list_results(rs.id)
            }

        area = run("region_area_sqkm")[region.id]
        assert run("region_population") == {region.id: population}

        # Each cell is the square, so each holds every restaurant. Under "share" a
        # point counts in one cell only (ADR 0021, `grid_point_ownership` =
        # "one_owner": the one cell a seeded draw on its coordinates picks, so the
        # three restaurants may land in different cells); under "legacy_predicates"
        # (legacy_v4_16) in every cell that touches it, as legacy.
        cells = run("grid_dest_count_restaurant")
        assert len(cells) == 3
        if methodology == "legacy_v4_16":
            assert sorted(cells.values()) == [3.0, 3.0, 3.0]
        else:
            assert sum(cells.values()) == 3.0
        assert set(run("grid_dest_count_bar").values()) == {0.0}

        assert run("dest_count_restaurant") == {region.id: 3.0}
        assert run("dest_count_cafe") == {region.id: 1.0}
        per_sqkm = run("dest_per_sqkm_restaurant")[region.id]
        assert per_sqkm == pytest.approx(3.0 / area)
        assert run("dest_per_sqkm_per_10kpop_restaurant")[region.id] == pytest.approx(
            per_sqkm / (population / 10_000)
        )
