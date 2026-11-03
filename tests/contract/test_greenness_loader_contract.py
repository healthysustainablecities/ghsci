"""Tier 3 — GreennessLoader against project_backend.

The only loader that writes observations alone, onto features other loaders made:
its batch must land on both engines and replace, not add to, its own earlier rows.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import shapely.wkb

from ghsci.loaders.builtins.greenness import GreennessLoader
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support import sentinel2 as s2
from tests._support.backends import ingestion_run, open_backend, open_project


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
                valid_from=datetime.now(UTC),
            )
            for ref, geom in refs.items()
        ]
    )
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
        applied={"features": rows},
    )


def _derive(
    backend: Any, project_id: ProjectId, tmp_path: Path, upstreams: dict[str, Any]
) -> CuratedWriteBatch:
    ctx = LoaderContext(
        project_id=project_id,
        source_id=_source(backend, "greenness").id,
        ingestion_run_id=ingestion_run(backend),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "art",
        params={"year": 2025},
        started_at=datetime.now(UTC),
    )
    return GreennessLoader().derive(ctx, upstreams)


@pytest.mark.contract
def test_observations_land_and_a_rerun_replaces_them(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, project_id = project_backend
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    upstreams = {
        "region": _upstream(
            backend, "region", "region", {"project_region": s2.utm_box(0, 400)}
        ),
        "open_space": _upstream(
            backend, "open_space", "open_space", {"park": s2.utm_box(50, 150)}
        ),
        "raster_grid": _upstream(
            backend,
            "raster_grid",
            "grid_cell",
            {"px_0_0": s2.utm_box(0, 200), "px_0_1": s2.utm_box(200, 400)},
        ),
    }
    for attempt in ("first", "again"):
        backend.apply_curated_write_batch(
            _derive(backend, project_id, tmp_path / attempt, upstreams)
        )

    def current(slug: str) -> dict[tuple[str, str], float | None]:
        return {
            (str(o.feature_id), o.attribute_key): o.value_numeric
            for o in backend.observation.list_current_observations(
                feature_type_slug=slug
            )
        }

    park = str(upstreams["open_space"].applied["features"][0].id)
    region = str(upstreams["region"].applied["features"][0].id)
    spaces, cells, regions = (
        current("open_space"),
        current("grid_cell"),
        current("region"),
    )
    assert len(spaces) == 2 and len(cells) == 4 and len(regions) == 1  # not doubled
    assert spaces[park, "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert spaces[park, "ndvi_valid_share"] == pytest.approx(1.0)
    assert regions[region, "green_share"] == pytest.approx(0.5, abs=1e-3)
    assert sorted(v for (_, k), v in cells.items() if k == "green_share") == [
        pytest.approx(0.0),
        pytest.approx(1.0),
    ]
