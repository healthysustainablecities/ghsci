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

import ghsci.indicators.builtins  # noqa: F401 - the catalog the planner reads
from ghsci.indicators.idl import ObservationInput
from ghsci.indicators.planner import resolve_indicator_run_args
from ghsci.indicators.registry import indicator_registry
from ghsci.loaders.builtins.greenness import (
    OBSERVATION_KEYS,
    OBSERVATION_SCOPES,
    GreennessLoader,
)
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.orchestration.resolver.apply_resolution import planned_loader_classes
from ghsci.settings.green_space import GreenSpaceConfig
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.testing import make_project_config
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
    assert len(spaces) == 3 and len(cells) == 4 and len(regions) == 1  # not doubled
    assert spaces[park, "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert spaces[park, "ndvi_valid_share"] == pytest.approx(1.0)
    assert regions[region, "green_share"] == pytest.approx(0.5, abs=1e-3)
    assert sorted(v for (_, k), v in cells.items() if k == "green_share") == [
        pytest.approx(0.0),
        pytest.approx(1.0),
    ]


GREEN_INDICATORS = {
    "green_cover_pct",
    "grid_green_cover_pct",
    "pct_access_500m_large_public_green_space_score",
    "pop_pct_access_500m_large_public_green_space_score",
    "sp_access_large_public_green_space_score",
    "sp_distance_large_public_green_space_m",
}


def _observation_inputs(keys: set[str]) -> set[tuple[str, str]]:
    """``(feature type, key)`` of what the catalog reads of ``keys``."""
    return {
        (str(inp.feature_type_slug), inp.attribute_key)
        for spec in indicator_registry.all_specs()
        for inp in spec.inputs.values()
        if isinstance(inp, ObservationInput) and inp.attribute_key in keys
    }


@pytest.mark.contract
def test_retiring_green_observations_takes_its_indicators_out_of_the_run(
    project_backend: tuple[Any, ProjectId],
) -> None:
    """``GreennessLoader`` writes only observations, on features other loaders
    keep. Switched off, those used to stay current, and the planner's probe of
    prior state kept scheduling the six indicators from a source the project had
    turned off. Provisioning now retires them, so the run is the one a project
    that never had green space gets, and switching back on brings them back. A year
    that finds nothing does the same through the loader's empty batch."""
    backend, _ = project_backend
    off = make_project_config()
    on = off.model_copy(update={"green_space": GreenSpaceConfig(enabled=True)})

    def provision(config: Any) -> Any:
        with backend.unit_of_work():
            return provision_apply(config, backend)

    def run(config: Any) -> list[str]:
        return resolve_indicator_run_args(config, backend).indicator_slugs

    provisioned = provision(off)
    source = _source(backend, "plan")
    specs = [c.__loader_spec__ for c in planned_loader_classes(off)]  # type: ignore[attr-defined]
    features = {
        row.type_slug: row
        for row in backend.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=provisioned.feature_type_ids[slug],
                    type_slug=slug,
                    source_id=source.id,
                    ingestion_run_id=ingestion_run(backend),
                    geometry_wkb_hex=shapely.wkb.dumps(s2.utm_box(0, 400))
                    .hex()
                    .upper(),
                    source_record_ref=slug,
                    valid_from=datetime.now(UTC),
                )
                for slug in {t for s in specs for t in s.produces_feature_types}
            ]
        )
    }

    def write(keys: set[str]) -> None:
        backend.observation.bulk_upsert_current_observations(
            [
                ObservationWrite(
                    feature_id=features[slug].id,
                    source_id=source.id,
                    ingestion_run_id=ingestion_run(backend),
                    attribute_key=key,
                    value_type="numeric",
                    value_numeric=1.0,
                    valid_from=datetime.now(UTC),
                )
                for slug, key in _observation_inputs(keys)
            ]
        )

    # What the rest of the plan writes (the grid's key is set per project).
    write(
        {k for s in specs for k in s.produces_observation_keys} | {"population_total"}
    )
    never_green = run(off)
    assert never_green and not GREEN_INDICATORS & set(never_green)

    provision(on)
    write(set(OBSERVATION_KEYS))
    green = run(on)
    assert set(green) - set(never_green) == GREEN_INDICATORS

    provision(off)
    assert run(off) == never_green

    # Green space back on, its loader writes the observations again.
    provision(on)
    assert run(on) == never_green
    write(set(OBSERVATION_KEYS))
    assert run(on) == green

    backend.apply_curated_write_batch(
        CuratedWriteBatch(retired_observation_scopes=list(OBSERVATION_SCOPES))
    )
    assert run(on) == never_green
