"""Tier 3 — GreennessLoader against project_backend.

It writes no feature, only values on those other loaders made: layers on the grid and
observations elsewhere. Its batch must land on both engines and replace, not add to, its
own earlier ones.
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
    GRID_KEYS,
    OBSERVATION_KEYS,
    OBSERVATION_SCOPES,
    GreennessLoader,
)
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.orchestration.resolver.apply_resolution import planned_loader_classes
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.testing import make_project_config
from tests._support import sentinel2 as s2
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.grid import LATTICE, write_layer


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
        params={},
        started_at=datetime.now(UTC),
    )
    # the layer as the search of this moment gives it, in a store of its own
    layer = s2.run_ndvi_year(tmp_path / "layer", {"region": upstreams["region"]})
    return GreennessLoader().derive(ctx, upstreams | {"ndvi_year": layer})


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
    spaces, regions = current("open_space"), current("region")
    # Not doubled, and nothing on the grid is a row.
    assert len(spaces) == 3 and len(regions) == 2
    assert current("grid_cell") == {}
    assert spaces[park, "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert spaces[park, "ndvi_valid_share"] == pytest.approx(1.0)
    assert regions[region, "green_share"] == pytest.approx(0.5, abs=1e-3)
    west, east = (f.id for f in upstreams["raster_grid"].applied["features"])
    layers = backend.grid_layers
    assert layers.keys() == ["green_share", "ndvi_mean"]
    assert layers.values("green_share") == {
        west: pytest.approx(1.0),
        east: pytest.approx(0.0),
    }
    assert layers.values("ndvi_mean") == {
        west: pytest.approx(2 / 3, abs=1e-3),
        east: pytest.approx(1 / 6, abs=1e-3),
    }


def _base_upstreams(backend: Any) -> dict[str, Any]:
    return {
        "region": _upstream(
            backend, "region", "region", {"project_region": s2.utm_box(0, 400)}
        ),
        "open_space": _upstream(
            backend, "open_space", "open_space", {"park": s2.utm_box(50, 150)}
        ),
        "raster_grid": _upstream(
            backend, "raster_grid", "grid_cell", {"px_0_0": s2.utm_box(0, 400)}
        ),
    }


def _current_area_green(backend: Any) -> dict[str, float | None]:
    rows = backend.observation.list_current_observations(
        feature_type_slug="custom_area"
    )
    assert all(o.attribute_key == "green_share" for o in rows)
    return {str(o.feature_id): o.value_numeric for o in rows}


@pytest.mark.contract
def test_each_custom_area_gets_one_green_share_and_replaced_areas_leave(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, project_id = project_backend
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    upstreams = _base_upstreams(backend)

    def apply_with(areas: dict[str, Any], attempt: str) -> list[str]:
        result = _upstream(backend, "custom_areas", "custom_area", areas)
        backend.apply_curated_write_batch(
            _derive(
                backend,
                project_id,
                tmp_path / attempt,
                upstreams | {"custom_areas": result},
            )
        )
        return [str(f.id) for f in result.applied["features"]]

    west, east = apply_with(
        {"west": s2.utm_box(0, 200), "east": s2.utm_box(200, 400)}, "first"
    )
    first = _current_area_green(backend)
    assert first == {west: pytest.approx(1.0), east: pytest.approx(0.0)}

    # The file replaced: the custom areas loader retires the old areas, and with
    # them their observations; green space measures the new ones.
    (middle,) = apply_with({"middle": s2.utm_box(100, 300)}, "again")
    assert _current_area_green(backend) == {middle: pytest.approx(0.5)}


@pytest.mark.contract
def test_failed_custom_areas_keeps_area_green_share(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed ``custom_areas`` is absent from the upstreams: green space still
    measures the city, and writes and retires nothing on the areas, which keep their
    last ``green_share`` (that phase fails, so no indicator reads it)."""
    backend, project_id = project_backend
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    upstreams = _base_upstreams(backend)
    areas = _upstream(
        backend, "custom_areas", "custom_area", {"west": s2.utm_box(0, 200)}
    )
    backend.apply_curated_write_batch(
        _derive(
            backend,
            project_id,
            tmp_path / "first",
            upstreams | {"custom_areas": areas},
        )
    )
    before = _current_area_green(backend)
    assert len(before) == 1

    batch = _derive(backend, project_id, tmp_path / "again", upstreams)
    assert batch.details_json["outcome"] == "ok"
    assert batch.retired_observation_scopes == batch.retired_grid_layers == []
    backend.apply_curated_write_batch(batch)
    assert _current_area_green(backend) == before


@pytest.mark.contract
@pytest.mark.parametrize("areas_ran", [True, False])
def test_a_year_with_nothing_found_retires_the_areas_green_share(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    areas_ran: bool,
) -> None:
    """Off the grid, retirement is by attribute key: a year that finds nothing retires
    every ``green_share``, the areas' included, whether or not ``custom_areas`` ran."""
    backend, project_id = project_backend
    catalogue = s2.scenes(tmp_path)
    monkeypatch.setattr(httpx, "post", s2.fake_search(catalogue, []))
    upstreams = _base_upstreams(backend) | {
        "custom_areas": _upstream(
            backend, "custom_areas", "custom_area", {"west": s2.utm_box(0, 200)}
        )
    }
    backend.apply_curated_write_batch(
        _derive(backend, project_id, tmp_path / "first", upstreams)
    )
    assert len(_current_area_green(backend)) == 1

    catalogue.clear()  # the next year: no scene
    if not areas_ran:
        del upstreams["custom_areas"]
    batch = _derive(backend, project_id, tmp_path / "again", upstreams)
    assert batch.details_json["outcome"] == "no_scenes"
    backend.apply_curated_write_batch(batch)
    assert _current_area_green(backend) == {}
    assert (
        backend.observation.list_current_observations(feature_type_slug="region") == []
    )


def _green_rows(backend: Any) -> list[tuple[str, str]]:
    return [
        (slug, o.attribute_key)
        for slug in ("open_space", "region", "custom_area", "grid_cell")
        for o in backend.observation.list_current_observations(feature_type_slug=slug)
    ]


@pytest.mark.contract
def test_no_clear_pixel_leaves_no_greenness_anywhere(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, project_id = project_backend
    catalogue = s2.scenes(tmp_path)
    monkeypatch.setattr(httpx, "post", s2.fake_search(catalogue, []))
    upstreams = _base_upstreams(backend) | {
        "custom_areas": _upstream(
            backend, "custom_areas", "custom_area", {"west": s2.utm_box(0, 200)}
        )
    }
    backend.apply_curated_write_batch(
        _derive(backend, project_id, tmp_path / "good", upstreams)
    )
    assert backend.grid_layers.keys() == ["green_share", "ndvi_mean"]
    assert set(_green_rows(backend)) == set(OBSERVATION_SCOPES)

    catalogue[:] = [s2.cloudy_scene(tmp_path)]
    batch = _derive(backend, project_id, tmp_path / "cloudy", upstreams)
    assert batch.details_json["outcome"] == "no_clear_pixel"
    backend.apply_curated_write_batch(batch)

    assert backend.grid_layers.keys() == []
    assert _green_rows(backend) == []


GREEN_INDICATORS = {
    "green_cover_pct",
    "green_index",
    "grid_distance_large_public_green_space_m",
    "grid_green_cover_pct",
    "grid_green_index",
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
def test_greens_credit_is_true_whichever_service_gave_the_scenes(
    project_backend: tuple[Any, ProjectId],
) -> None:
    """The row is written once, and a project can move between Earth Engine and
    Earth Search, so its credit names neither."""
    backend, _ = project_backend
    with backend.unit_of_work():
        provision_apply(make_project_config(), backend)
    (row,) = [r for r in backend.source_catalog.list() if r.slot_name == "greenness"]
    assert row.attribution == "Contains modified Copernicus Sentinel data"


@pytest.mark.contract
def test_retiring_green_observations_takes_its_indicators_out_of_the_run(
    project_backend: tuple[Any, ProjectId],
) -> None:
    """``GreennessLoader`` writes only values, on features other loaders keep, so its
    indicators run on what is current in the store. A year that finds nothing retires
    those through the loader's empty batch, and the run is the one a project with no
    green value gets."""
    backend, _ = project_backend
    config = make_project_config()

    def run() -> list[str]:
        return resolve_indicator_run_args(config, backend).indicator_slugs

    with backend.unit_of_work():
        provisioned = provision_apply(config, backend)
    source = _source(backend, "plan")
    specs = [c.__loader_spec__ for c in planned_loader_classes(config)]  # type: ignore[attr-defined]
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
                    attributes_json={"row": 0, "col": 0},
                    valid_from=datetime.now(UTC),
                )
                for slug in {t for s in specs for t in s.produces_feature_types}
            ]
        )
    }
    backend.grid_layers.record_grid(LATTICE)

    def write(keys: set[str]) -> None:
        # no custom areas in this project: their green_share has no feature
        scopes = {s for s in _observation_inputs(keys) if s[0] in features}
        layers = {(slug, key) for slug, key in scopes if slug == "grid_cell"}
        for slug, key in layers:
            write_layer(backend, key, {features[slug].id: 1.0})
        backend.observation.write_current_observations(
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
                for slug, key in scopes - layers
            ]
        )

    # What the rest of the plan writes (the grid's key is set per project).
    write(
        {k for s in specs for k in s.produces_observation_keys} - set(OBSERVATION_KEYS)
        | {"population_total"}
    )
    never_green = run()
    assert never_green and not GREEN_INDICATORS & set(never_green)

    write(set(OBSERVATION_KEYS))
    green = run()
    assert set(green) - set(never_green) == GREEN_INDICATORS

    backend.apply_curated_write_batch(
        CuratedWriteBatch(
            retired_observation_scopes=list(OBSERVATION_SCOPES),
            retired_grid_layers=list(GRID_KEYS),
        )
    )
    assert run() == never_green

    # The next good year, its loader writes the observations again.
    write(set(OBSERVATION_KEYS))
    assert run() == green
