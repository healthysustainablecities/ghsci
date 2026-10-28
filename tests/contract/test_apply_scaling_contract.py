"""The curated write path scales linearly on a re-run.

London's grid write took most of an hour twice while smaller cities were fine:
2,802 s on 2026-09-08 and 5,878 s on 2026-10-01. Each time the cause was a
statement whose cost was cells x existing rows. Fixture tests hold a dozen rows,
where n^2 and n look the same, so this test re-applies a grid over its points
at two sizes. Four times the rows must cost well under the sixteen times a
quadratic statement would.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import shapely

from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
    ColumnarRelationships,
)
from ghsci.storage.ids import FeatureId
from tests._support.backends import ingestion_run, open_backend, open_project
from tests.contract.test_sample_point_loader_contract import (
    _seed_sample_point_feature_type_and_source,
)

# Seeding 300,000 rows per backend took ~4 minutes of every push's contract tier
# (243 s on Postgres alone) to guard a defect only a change to the write path can
# reintroduce. It runs nightly and by hand in indicator-cert.yml
# (`make test-scaling`): a scaling regression is slow, not wrong.
pytestmark = pytest.mark.scaling

_POINTS_PER_CELL = 4
_WKB = bytes(shapely.to_wkb(shapely.Point(0, 0), hex=False))


def _batch(
    ctx: dict[str, Any],
    ids: list[FeatureId],
    prefix: str,
    parents: list[FeatureId] | None,
) -> ColumnarCuratedBatch:
    n = len(ids)
    return ColumnarCuratedBatch(
        features=ColumnarFeatures(
            ids=ids,
            geometry_wkb=[_WKB] * n,
            source_record_ref=[f"{prefix}{i}" for i in range(n)],
            attributes_json=[{}] * n,
            feature_type_id=ctx["feature_type"].id,
            type_slug="sample_point",
            source_id=ctx["source"].id,
            ingestion_run_id=ctx["run_id"],
            valid_from=ctx["valid_from"],
        ),
        relationships=None
        if parents is None
        else ColumnarRelationships(
            parent_ids=parents,
            child_idx=np.arange(n, dtype=np.int64),
            relationship_kind="spatial_containment",
            derived_from_ingestion_run_id=ctx["run_id"],
            valid_from=ctx["valid_from"],
        ),
        materialize_applied_rows=False,
    )


def _grid_reapply_seconds(backend_kind: str, root: Path, cells: int) -> float:
    """Seed region -> cells -> points, then time re-applying the unchanged cells.

    The cells keep their ids and already parent points: exactly a re-run.
    """
    with open_backend(backend_kind, root) as b:
        backend = open_project(b).backend
        feature_type, source = _seed_sample_point_feature_type_and_source(backend)
        ctx = {
            "feature_type": feature_type,
            "source": source,
            "run_id": ingestion_run(backend),
            "valid_from": datetime.now(UTC),
        }
        region = [FeatureId(uuid4())]
        backend.apply_curated_write_batch(_batch(ctx, region, "region", None))
        cell_ids = [FeatureId(uuid4()) for _ in range(cells)]
        backend.apply_curated_write_batch(_batch(ctx, cell_ids, "cell", region * cells))
        point_parents = [c for c in cell_ids for _ in range(_POINTS_PER_CELL)]
        backend.apply_curated_write_batch(
            _batch(
                ctx,
                [FeatureId(uuid4()) for _ in point_parents],
                "point",
                point_parents,
            )
        )
        timings = []
        for _ in range(2):
            started = time.perf_counter()
            backend.apply_curated_write_batch(
                _batch(ctx, cell_ids, "cell", region * cells)
            )
            timings.append(time.perf_counter() - started)
        return min(timings)


def test_grid_reapply_scales_linearly(backend_kind: str, tmp_path: Path) -> None:
    small = _grid_reapply_seconds(backend_kind, tmp_path / "small", 15_000)
    large = _grid_reapply_seconds(backend_kind, tmp_path / "large", 60_000)
    # Linear is about 4x and quadratic about 16x. The half second absorbs
    # fixed per-apply costs and runner noise at these sizes.
    assert large < 8 * small + 0.5, (
        f"re-applying 4x the cells took {large:.2f} s against {small:.2f} s: "
        "a write statement is growing faster than linearly"
    )
