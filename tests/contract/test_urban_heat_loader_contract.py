"""Tier 3 — UrbanHeatLoader's batch against project_backend.

Its batch mixes layers on the grid with text observations on the region: both must land
on both engines and replace, not add to, its own earlier ones. The batch is the loader's
own (``_batch``), from columns as legacy's method gives them.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import shapely.wkb

from ghsci.loaders.builtins._heat_keys import LEGACY_RESULT_KEYS
from ghsci.loaders.builtins.urban_heat import CELL_KEYS, _batch
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support import sentinel2 as s2
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.grid import LATTICE


@pytest.fixture
def project_backend(
    backend_kind: str, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b, project_id).backend, project_id


def _source(backend: Any, slot: str) -> Any:
    return backend.source_catalog.register_or_get_source(
        slot_name=slot,
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader=slot,
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": slot,
            "attribution": "x",
            "license": "Unknown",
            "citations": [],
        },
    )


def _upstream(backend: Any, role: str, slug: str, refs: dict[str, Any]) -> Any:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug=slug, name=slug, geometry_family="polygon"
    )
    source = _source(backend, role)
    rows = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug=slug,
                source_id=source.id,
                ingestion_run_id=ingestion_run(backend),
                geometry_wkb_hex=shapely.wkb.dumps(geom).hex().upper(),
                source_record_ref=ref,
                attributes_json={"row": 0, "col": col},
                valid_from=datetime.now(UTC),
            )
            for col, (ref, geom) in enumerate(refs.items())
        ]
    )
    if slug == "grid_cell":
        backend.grid_layers.record_grid(LATTICE)
    return LoaderRunResult(
        loader_cls=type(f"Fake{role}", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role=role,
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=rows[0].ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": rows, "observations": []},
    )


#: Legacy's columns on the two cells: an input with a cell that has no value, one with
#: an infinite value, one with none at all, and two results.
COLUMNS = {
    "lst_c": ("degC", np.array([30.5, np.nan])),
    "ndbi": ("NDBI", np.array([np.inf, 0.1], dtype=np.float32)),
    "shdi": ("score_0_100", np.array([np.nan, np.nan])),
    LEGACY_RESULT_KEYS["guhvi"]: ("score_0_100", np.array([41.0, 60.0])),
    LEGACY_RESULT_KEYS["guhvi_class"]: ("index", np.array([2.0, 5.0])),
}


def _derive(
    backend: Any,
    project_id: ProjectId,
    tmp_path: Path,
    upstreams: dict[str, Any],
    columns: dict[str, tuple[str, np.ndarray]] = COLUMNS,
) -> CuratedWriteBatch:
    ctx = LoaderContext(
        project_id=project_id,
        source_id=_source(backend, "urban_heat").id,
        ingestion_run_id=ingestion_run(backend),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "art",
        params={"method": "legacy_open"},
        started_at=datetime.now(UTC),
    )
    (region,) = upstreams["region"].applied["features"]
    return _batch(ctx, region, upstreams, columns, {}, ["2025-06-01", "2025-10-01"])


def _upstreams(backend: Any) -> dict[str, Any]:
    return {
        "region": _upstream(
            backend, "region", "region", {"project_region": s2.utm_box(0, 400)}
        ),
        "raster_grid": _upstream(
            backend,
            "raster_grid",
            "grid_cell",
            {"px_0_0": s2.utm_box(0, 200), "px_0_1": s2.utm_box(200, 400)},
        ),
    }


@pytest.mark.contract
def test_no_heat_value_is_a_row(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    batch = _derive(backend, project_id, tmp_path, _upstreams(backend))

    assert {o.attribute_key for o in batch.observations} == {
        "hot_season_start",
        "hot_season_end",
    }
    written = [w.attribute_key for w in batch.grid_layers]
    assert written == batch.details_json["keys_written"]
    assert set(written) == set(COLUMNS) - {"shdi"}
    # every key is written or retired, so nothing of another setting stays
    assert set(batch.retired_observation_scopes) == {
        ("grid_cell", key) for key in CELL_KEYS if key not in written
    }
    for layer in batch.grid_layers:
        assert layer.unit == COLUMNS[layer.attribute_key][0]
        assert layer.lineage_json == {"hot_season": ["2025-06-01", "2025-10-01"]}
        assert layer.ingestion_run_id == batch.observations[0].ingestion_run_id


@pytest.mark.contract
def test_values_land_and_a_rerun_replaces_them(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
) -> None:
    backend, project_id = project_backend
    upstreams = _upstreams(backend)
    west, east = (f.id for f in upstreams["raster_grid"].applied["features"])
    for attempt in ("first", "again"):
        backend.apply_curated_write_batch(
            _derive(backend, project_id, tmp_path / attempt, upstreams)
        )

    layers = backend.grid_layers
    assert layers.keys() == sorted(set(COLUMNS) - {"shdi"})
    assert layers.values("lst_c", include_nulls=True) == {west: 30.5, east: None}
    # the float32 as the float64 it is, not the decimal it was written as
    assert layers.values("ndbi", include_nulls=True) == {
        west: None,
        east: float(np.float32(0.1)),
    }
    assert (
        backend.observation.list_current_observations(feature_type_slug="grid_cell")
        == []
    )
    season = backend.observation.list_current_observations(feature_type_slug="region")
    assert {o.attribute_key: o.value_text for o in season} == {
        "hot_season_start": "2025-06-01",
        "hot_season_end": "2025-10-01",
    }

    # a run that measures less leaves nothing of the one before
    less = {"lst_c": COLUMNS["lst_c"]}
    backend.apply_curated_write_batch(
        _derive(backend, project_id, tmp_path / "less", upstreams, less)
    )
    assert layers.keys() == ["lst_c"]
