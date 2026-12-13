"""Tier 3 — Feature + Observation current-row uniqueness invariants.

Parametrized over the registered storage backends. The architectural invariants
under test:

* ``curated.feature``: exactly one row with ``is_current = true`` per
  ``(feature_type_id, source_id, source_record_ref)``.
* ``curated.observation``: exactly one row with ``is_current = true``
  per ``(feature_id, attribute_key)``.
* The repository's bulk_* method is the only legal write path; it
  retires-old + inserts-new in a single logical transaction.

Per ``02_DATABASE_ARCHITECTURE.md``: DuckDB v1.5 lacks partial unique
indexes, so the invariant is a repository-layer guarantee. Memory and
DuckDB implementations satisfy it via the same algorithm; this suite
verifies both.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pyarrow.parquet as pq
import pytest

from ghsci.loaders.types import CuratedWriteBatch
from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IndicatorResultGenerationId,
    IngestionRunId,
    ScenarioId,
    TaskId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
)
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.observations import written_rows


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


# A unit-square polygon in EPSG:4326 — minimum valid WKB for a polygon.
_POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"


def _seed(backend: Any) -> tuple[FeatureTypeId, DataSourceId, IngestionRunId]:
    """Insert the FK ancestors for a feature row."""
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "GHS-POP",
            "attribution": "© JRC",
            "license": "CC-BY-4.0",
            "citations": ["x"],
        },
    )
    # ingestion_run_id is application-level cross-schema; use any UUID.
    return ftype.id, source.id, ingestion_run(backend)


def _feature_write(
    *,
    ftype_id: FeatureTypeId,
    src_id: DataSourceId,
    run_id: IngestionRunId,
    record_ref: str = "cell_1",
) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype_id,
        type_slug="grid_cell",
        source_id=src_id,
        ingestion_run_id=run_id,
        geometry_wkb_hex=_POLY_WKB_HEX,
        source_record_ref=record_ref,
        valid_from=datetime.now(UTC),
    )


def _feature_write_with_id(
    *,
    ftype_id: FeatureTypeId,
    src_id: DataSourceId,
    run_id: IngestionRunId,
    feature_id: FeatureId,
    record_ref: str,
    attrs: dict[str, object],
) -> FeatureWrite:
    return _feature_write(
        ftype_id=ftype_id,
        src_id=src_id,
        run_id=run_id,
        record_ref=record_ref,
    ).model_copy(update={"id": feature_id, "attributes_json": attrs})


def _obs_write(
    *,
    feature_id: FeatureId,
    src_id: DataSourceId,
    run_id: IngestionRunId,
    attribute_key: str = "population_total",
    value_numeric: float = 100.0,
) -> ObservationWrite:
    return ObservationWrite(
        feature_id=feature_id,
        source_id=src_id,
        ingestion_run_id=run_id,
        attribute_key=attribute_key,
        value_type="numeric",
        value_numeric=value_numeric,
        valid_from=datetime.now(UTC),
    )


# ---- FeatureRepository ----


@pytest.mark.contract
def test_bulk_insert_features_returns_current_rows(project_backend: Any) -> None:
    ftype, src, run = _seed(project_backend)
    rows = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    assert len(rows) == 1
    assert rows[0].is_current is True
    assert rows[0].valid_to is None
    assert rows[0].geometry_wkb_hex.startswith(("0103", "0106"))


@pytest.mark.contract
def test_list_current_feature_ids_matches_wide_read(project_backend: Any) -> None:
    """The narrow projection must preserve the exact current identity set."""
    ftype, src, run = _seed(project_backend)
    project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref="a"),
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref="b"),
        ]
    )
    ids = project_backend.feature.list_current_feature_ids(
        feature_type_slug="grid_cell"
    )
    rows = project_backend.feature.list_current_features(feature_type_slug="grid_cell")
    assert ids == [row.id for row in rows]


@pytest.mark.contract
def test_spatial_feature_projection_matches_wide_read(project_backend: Any) -> None:
    """Compact spatial rows retain every field a geometry kernel can consume."""
    ftype, src, run = _seed(project_backend)
    project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run).model_copy(
                update={"attributes_json": {"area_km2": 1.25}}
            )
        ]
    )
    [wide] = project_backend.feature.list_current_features(
        feature_type_slug="grid_cell"
    )
    [spatial] = project_backend.feature.list_current_spatial_features(
        feature_type_slug="grid_cell"
    )
    assert spatial.id == wide.id
    assert spatial.ingestion_run_id == wide.ingestion_run_id
    assert spatial.type_slug == wide.type_slug
    assert spatial.geometry_wkb_hex == wide.geometry_wkb_hex
    assert spatial.attributes_json == wide.attributes_json


@pytest.mark.contract
def test_point_feature_columns_match_the_spatial_read(project_backend: Any) -> None:
    """Point columns hold what decoding the spatial rows gives: the same
    features in the same order, the same coordinates, and each attribute as the
    text a dict lookup turns into the same ``str``/``float`` — a JSON null kept
    apart from an absent key."""
    import shapely
    from shapely.geometry import Point

    _ftype, src, run = _seed(project_backend)
    ptype = project_backend.feature_type.upsert_feature_type(
        type_slug="sample_point", name="Sample point", geometry_family="point"
    )
    attributes: list[dict[str, object]] = [
        {"n1": "101", "n2": 202, "n1_distance": 12.5, "n2_distance": 1e-07},
        {"n1": None, "n2": "9", "n1_distance": 0.30000000000000004},
        {},
    ]
    coords = [(0.25, 51.5), (-0.125, 51.25), (1e-9, 0.0)]
    project_backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ptype.id,
                type_slug="sample_point",
                source_id=src,
                ingestion_run_id=run,
                geometry_wkb_hex=shapely.to_wkb(Point(xy), hex=True),
                source_record_ref=f"sp_{i}",
                attributes_json=attrs,
                valid_from=datetime.now(UTC),
            )
            for i, (xy, attrs) in enumerate(zip(coords, attributes, strict=True))
        ]
    )
    keys = ("n1", "n2", "n1_distance", "n2_distance", "absent")

    points = project_backend.feature.list_current_point_features(
        feature_type_slug="sample_point", attribute_keys=keys
    )
    spatial = project_backend.feature.list_current_spatial_features(
        feature_type_slug="sample_point"
    )

    assert points.ids == [row.id for row in spatial]
    assert points.ingestion_run_ids == [row.ingestion_run_id for row in spatial]
    decoded = shapely.from_wkb([row.geometry_wkb_hex for row in spatial])
    assert points.x.tolist() == shapely.get_x(decoded).tolist()
    assert points.y.tolist() == shapely.get_y(decoded).tolist()
    for key in keys:
        for text, row in zip(points.attributes[key], spatial, strict=True):
            stored = row.attributes_json
            if key not in stored:
                assert text is None
            elif stored[key] is None:
                assert text == "null"
            elif isinstance(stored[key], str | int):
                assert text == str(stored[key])
            else:
                assert float(text) == float(stored[key])


@pytest.mark.contract
def test_bulk_insert_features_retires_prior_current(project_backend: Any) -> None:
    """Architectural invariant: only ONE current row per identity.

    Codex M6 review #28 added a content-equality optimization:
    re-inserting the SAME content (same identity tuple AND same
    geometry/attrs/type/name) is a no-op that preserves the prior
    feature_id. Different content still triggers retire-then-insert.
    """
    import shapely.geometry
    import shapely.wkb

    ftype, src, run = _seed(project_backend)
    other_wkb = (
        shapely.wkb.dumps(shapely.geometry.box(2.0, 2.0, 3.0, 3.0)).hex().upper()
    )

    [first] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )

    # Same content again → no-op, preserves the existing id.
    [same] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    assert same.id == first.id

    # Different content (new geometry) → retire-then-insert, new id.
    different = _feature_write(ftype_id=ftype, src_id=src, run_id=run)
    different = different.model_copy(update={"geometry_wkb_hex": other_wkb})
    [second] = project_backend.feature.bulk_insert_features([different])

    assert second.id != first.id
    listed = project_backend.feature.list_current_features(
        feature_type_slug="grid_cell"
    )
    assert {r.id for r in listed} == {second.id}


@pytest.mark.contract
def test_bulk_insert_features_retires_absent_orphans(project_backend: Any) -> None:
    """Orphan retirement on re-apply: a re-apply (a NEW ingestion run)
    emitting a DIFFERENT record_ref set must retire the prior set, not leave
    it orphaned as current.

    Regression for the "doubled grid" bug — RasterGridLoader re-running
    after the population raster/AOI changed wrote a fresh ``px_*`` grid
    while the prior grid stayed ``is_current``, so the map rendered two
    overlapping grids. The incoming batch's ingestion run is authoritative
    for its ``(feature_type_id, source_id)``: refs absent from a NEW-run batch
    are retired; overlapping refs are preserved (no-op) or replaced. (Two
    batches under the SAME run coexist — see
    ``test_bulk_insert_features_same_run_batches_coexist``.)
    """
    ftype, src, run = _seed(project_backend)
    # A real re-apply opens a NEW ingestion run; orphan retirement keys on it.
    run2 = ingestion_run(project_backend)
    run3 = ingestion_run(project_backend)

    # Grid A: refs a1, a2, a3.
    project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref=r)
            for r in ("a1", "a2", "a3")
        ]
    )

    # Grid B: a DISJOINT ref set (b1, b2) on a NEW run — the prior grid vanishes.
    grid_b = project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run2, record_ref=r)
            for r in ("b1", "b2")
        ]
    )
    listed = project_backend.feature.list_current_features(
        feature_type_slug="grid_cell"
    )
    assert {r.source_record_ref for r in listed} == {"b1", "b2"}
    assert {r.id for r in listed} == {r.id for r in grid_b}

    # Partial overlap on ANOTHER new run: c-batch shares b1 (preserved no-op)
    # and drops b2, adds c1. Only b2 should be retired.
    [b1_row] = [r for r in grid_b if r.source_record_ref == "b1"]
    project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run3, record_ref=r)
            for r in ("b1", "c1")
        ]
    )
    listed = project_backend.feature.list_current_features(
        feature_type_slug="grid_cell"
    )
    assert {r.source_record_ref for r in listed} == {"b1", "c1"}
    # b1 was unchanged content → its feature_id is preserved (no churn).
    preserved = {r.source_record_ref: r.id for r in listed}
    assert preserved["b1"] == b1_row.id


@pytest.mark.contract
def test_bulk_insert_features_same_run_batches_coexist(project_backend: Any) -> None:
    """Orphan retirement keys on the ingestion run: two ``bulk_insert_features``
    batches written under the SAME run for one (feature_type, source) are
    incremental ADDS that coexist — only a NEW run (a genuine re-apply) retires
    absent refs. Without the run guard, the doubled-grid sweep would falsely
    nuke siblings whenever a loader (or a test seam) writes a source's features
    in more than one same-run batch (e.g. a decoy/drift feature added after the
    canonical set). Counterpart to
    ``test_bulk_insert_features_retires_absent_orphans``.
    """
    ftype, src, run = _seed(project_backend)
    project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref=r)
            for r in ("a1", "a2")
        ]
    )
    # Second batch, SAME run, DISJOINT ref → a pure add, not a re-apply.
    project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref="a3")]
    )
    listed = project_backend.feature.list_current_features(
        feature_type_slug="grid_cell"
    )
    assert {r.source_record_ref for r in listed} == {"a1", "a2", "a3"}


@pytest.mark.contract
def test_distinct_record_refs_are_separate_features(
    project_backend: Any,
) -> None:
    ftype, src, run = _seed(project_backend)
    rows = project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref="a"),
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref="b"),
        ]
    )
    listed = project_backend.feature.list_current_features()
    assert len(listed) == 2
    assert {r.source_record_ref for r in rows} == {"a", "b"}


@pytest.mark.contract
def test_get_unknown_feature_raises(project_backend: Any) -> None:
    with pytest.raises(NotFoundError):
        project_backend.feature.get(FeatureId(uuid4()))


@pytest.mark.contract
def test_list_current_features_filters_by_type(project_backend: Any) -> None:
    ftype, src, run = _seed(project_backend)
    project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    matched = project_backend.feature.list_current_features(
        feature_type_slug="grid_cell"
    )
    assert len(matched) == 1
    other = project_backend.feature.list_current_features(feature_type_slug="region")
    assert other == []


@pytest.mark.contract
def test_feature_presence_probe_does_not_materialize_rows(
    project_backend: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ftype, src, run = _seed(project_backend)
    project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )

    def _unexpected_materialization(_row: dict[str, Any]) -> Any:
        raise AssertionError("presence probes must not construct FeatureRow objects")

    monkeypatch.setattr(
        "ghsci.storage.duckdb.feature._row_from_dict",
        _unexpected_materialization,
    )
    assert project_backend.feature.exists_current_feature_type("grid_cell") is True
    assert project_backend.feature.exists_current_feature_type("region") is False


@pytest.mark.contract
def test_feature_baseline_pagination_is_keyset_complete(project_backend: Any) -> None:
    ftype, src, run = _seed(project_backend)
    project_backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{index}"
            )
            for index in range(3)
        ]
    )

    expected = project_backend.feature.list_current_features()
    first = project_backend.feature.list_current_features(limit=2)
    second = project_backend.feature.list_current_features(
        cursor=str(first[-1].id), limit=2
    )

    assert [row.id for row in [*first, *second]] == [row.id for row in expected]


@pytest.mark.contract
def test_flatgeobuf_export_streams_current_layer(
    project_backend: Any, tmp_path: Path
) -> None:
    ftype, src, run = _seed(project_backend)
    [feature] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    project_backend.observation.write_current_observations(
        [_obs_write(feature_id=feature.id, src_id=src, run_id=run)]
    )
    output = tmp_path / "grid.fgb"

    project_backend.feature.export_layer_flatgeobuf(
        type_slug="grid_cell",
        output_path=output,
        include_observation="population_total",
    )

    assert output.read_bytes().startswith(b"fgb")
    assert output.stat().st_size > 1_000


@pytest.mark.contract
def test_scenario_baseline_passthrough(project_backend: Any) -> None:
    """Reading with a scenario that has no relevant deltas returns
    the baseline rows unchanged (the overlay is empty)."""
    ftype, src, run = _seed(project_backend)
    [feature] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    sid = project_backend.scenario.create_scenario(
        project_id=project_backend.contract_project_id,
        name="empty",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    got = project_backend.feature.get(feature.id, scenario_id=sid)
    assert got.id == feature.id
    listed = project_backend.feature.list_current_features(scenario_id=sid)
    assert {r.id for r in listed} == {feature.id}


# ---- ObservationRepository ----


@pytest.mark.contract
def test_bulk_upsert_observations_returns_current_rows(
    project_backend: Any,
) -> None:
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    [obs] = written_rows(
        project_backend.observation,
        [_obs_write(feature_id=feat.id, src_id=src, run_id=run)],
    )
    assert obs.is_current is True
    assert obs.value_numeric == 100.0


@pytest.mark.contract
def test_bulk_upsert_observations_retires_prior_current(
    project_backend: Any,
) -> None:
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    [first] = written_rows(
        project_backend.observation,
        [_obs_write(feature_id=feat.id, src_id=src, run_id=run, value_numeric=1.0)],
    )
    [second] = written_rows(
        project_backend.observation,
        [_obs_write(feature_id=feat.id, src_id=src, run_id=run, value_numeric=2.0)],
    )
    assert first.id != second.id

    listed = project_backend.observation.list_current_observations(
        feature_type_slug="grid_cell"
    )
    assert {r.id for r in listed} == {second.id}
    assert listed[0].value_numeric == 2.0


@pytest.mark.contract
def test_distinct_attributes_independent_currents(project_backend: Any) -> None:
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    project_backend.observation.write_current_observations(
        [
            _obs_write(
                feature_id=feat.id,
                src_id=src,
                run_id=run,
                attribute_key="population_total",
                value_numeric=100,
            ),
            _obs_write(
                feature_id=feat.id,
                src_id=src,
                run_id=run,
                attribute_key="density",
                value_numeric=42,
            ),
        ]
    )
    listed = project_backend.observation.list_current_observations(
        feature_type_slug="grid_cell"
    )
    keys = {r.attribute_key for r in listed}
    assert keys == {"population_total", "density"}


@pytest.mark.contract
def test_list_current_observations_by_attribute_and_type(
    project_backend: Any,
) -> None:
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    project_backend.observation.write_current_observations(
        [_obs_write(feature_id=feat.id, src_id=src, run_id=run)]
    )
    rows = project_backend.observation.list_current_observations(
        attribute_key="population_total",
        feature_type_slug="grid_cell",
    )
    assert {r.feature_id for r in rows} == {feat.id}


@pytest.mark.contract
def test_list_current_observations_without_attribute_key_returns_every_key(
    project_backend: Any,
) -> None:
    """``attribute_key=None`` is what a loader-result rehydrate needs: the
    manifest records produced feature types but not attribute keys, so
    reproducing an upstream's observations means listing all of them."""
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    project_backend.observation.write_current_observations(
        [
            _obs_write(feature_id=feat.id, src_id=src, run_id=run),
            _obs_write(
                feature_id=feat.id, src_id=src, run_id=run, attribute_key="density"
            ),
        ]
    )
    rows = project_backend.observation.list_current_observations(
        attribute_key=None, feature_type_slug="grid_cell"
    )
    assert {r.attribute_key for r in rows} == {"population_total", "density"}
    assert all(r.feature_id == feat.id for r in rows)
    # Baseline-only: an overlay is defined per attribute.
    with pytest.raises(ValueError, match="baseline-only"):
        project_backend.observation.list_current_observations(
            attribute_key=None,
            feature_type_slug="grid_cell",
            scenario_id=ScenarioId(uuid4()),
        )


@pytest.mark.contract
def test_observation_presence_probe_does_not_materialize_rows(
    project_backend: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    project_backend.observation.write_current_observations(
        [_obs_write(feature_id=feat.id, src_id=src, run_id=run)]
    )

    def _unexpected_materialization(_row: dict[str, Any]) -> Any:
        raise AssertionError(
            "presence probes must not construct ObservationRow objects"
        )

    monkeypatch.setattr(
        "ghsci.storage.duckdb.observation._row_from_dict",
        _unexpected_materialization,
    )
    assert (
        project_backend.observation.exists_current_observation(
            attribute_key="population_total",
            feature_type_slug="grid_cell",
        )
        is True
    )
    assert (
        project_backend.observation.exists_current_observation(
            attribute_key="missing",
            feature_type_slug="grid_cell",
        )
        is False
    )


@pytest.mark.contract
def test_observation_baseline_pagination_is_keyset_complete(
    project_backend: Any,
) -> None:
    ftype, src, run = _seed(project_backend)
    features = project_backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{index}"
            )
            for index in range(3)
        ]
    )
    project_backend.observation.write_current_observations(
        [
            _obs_write(
                feature_id=feature.id,
                src_id=src,
                run_id=run,
                value_numeric=float(index),
            )
            for index, feature in enumerate(features)
        ]
    )

    filters = {
        "attribute_key": "population_total",
        "feature_type_slug": "grid_cell",
    }
    expected = project_backend.observation.list_current_observations(**filters)
    first = project_backend.observation.list_current_observations(**filters, limit=2)
    second = project_backend.observation.list_current_observations(
        **filters, cursor=str(first[-1].id), limit=2
    )

    assert [row.id for row in [*first, *second]] == [row.id for row in expected]


@pytest.mark.contract
def test_indicator_read_excludes_observations_on_retired_features(
    project_backend: Any,
) -> None:
    """Observation reads gate on ``feature.is_current``.

    When an orphaning re-apply retires a feature (its record_ref drops
    out of the new batch), the observation repo's per-feature retirement
    leaves that feature's observation ``is_current`` (it only retires
    ``feature_id IN batch``). Indicator reads must NOT pick up those
    dangling values, or population density double-counts across the
    orphaned grid. Both ``list_current_observations`` and
    ``list_current_values`` must exclude them.
    """
    ftype, src, run = _seed(project_backend)

    # Grid A (ref a1) with a population value.
    [feat_a] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref="a1")]
    )
    project_backend.observation.write_current_observations(
        [_obs_write(feature_id=feat_a.id, src_id=src, run_id=run, value_numeric=1.0)]
    )

    # Orphaning re-apply on a NEW ingestion run: disjoint grid B (ref b1)
    # retires feat_a. Its observation is left dangling (current obs on a
    # retired feature).
    run2 = ingestion_run(project_backend)
    [feat_b] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run2, record_ref="b1")]
    )
    project_backend.observation.write_current_observations(
        [_obs_write(feature_id=feat_b.id, src_id=src, run_id=run2, value_numeric=2.0)]
    )

    obs_rows = project_backend.observation.list_current_observations(
        attribute_key="population_total",
        feature_type_slug="grid_cell",
    )
    assert {r.feature_id for r in obs_rows} == {feat_b.id}

    values = project_backend.observation.list_current_values(
        attribute_key="population_total",
        feature_type_slug="grid_cell",
    )
    assert values == {feat_b.id: 2.0}


@pytest.mark.contract
def test_apply_batch_remaps_observations_to_replaced_feature(
    project_backend: Any, tmp_path: Path
) -> None:
    """Batch-level identity map: observations follow replacement feature ids.

    A loader may reuse the same provisional deterministic id for a logical
    feature. When changed feature content forces retire-then-insert, the storage
    batch boundary must attach the new observation to the actual current row id
    and retire the old observation on the retired feature.
    """
    ftype, src, run = _seed(project_backend)
    provisional = FeatureId(uuid4())

    first_feature = _feature_write_with_id(
        ftype_id=ftype,
        src_id=src,
        run_id=run,
        feature_id=provisional,
        record_ref="px_1_1",
        attrs={"version": 1},
    )
    project_backend.apply_curated_write_batch(
        CuratedWriteBatch(
            features=[first_feature],
            observations=[
                _obs_write(
                    feature_id=provisional,
                    src_id=src,
                    run_id=run,
                    value_numeric=1.0,
                )
            ],
        )
    )

    run2 = ingestion_run(project_backend)
    second_feature = _feature_write_with_id(
        ftype_id=ftype,
        src_id=src,
        run_id=run2,
        feature_id=provisional,
        record_ref="px_1_1",
        attrs={"version": 2},
    )
    applied = project_backend.apply_curated_write_batch(
        CuratedWriteBatch(
            features=[second_feature],
            observations=[
                _obs_write(
                    feature_id=provisional,
                    src_id=src,
                    run_id=run2,
                    value_numeric=2.0,
                )
            ],
        )
    )
    [current_feature] = applied["features"]
    assert current_feature.id != provisional

    values = project_backend.observation.list_current_values(
        attribute_key="population_total", feature_type_slug="grid_cell"
    )
    assert values == {current_feature.id: 2.0}
    # Nothing stays current on the retired feature. The export does not gate on
    # feature currency (list_current_observations does), so it would show one.
    out = tmp_path / "observations.parquet"
    project_backend.observation.export_current_observations_parquet(output_path=out)
    exported = pq.read_table(out, columns=["feature_id"]).column(0).to_pylist()
    assert str(provisional) not in exported


@pytest.mark.contract
def test_apply_batch_remaps_relationship_endpoints_to_replaced_features(
    project_backend: Any,
) -> None:
    """Batch-level identity map remaps both parent and child endpoints."""
    ftype, src, run = _seed(project_backend)
    parent_provisional = FeatureId(uuid4())
    child_provisional = FeatureId(uuid4())

    def batch(run_id: IngestionRunId, version: int) -> CuratedWriteBatch:
        parent = _feature_write_with_id(
            ftype_id=ftype,
            src_id=src,
            run_id=run_id,
            feature_id=parent_provisional,
            record_ref="parent",
            attrs={"version": version},
        )
        child = _feature_write_with_id(
            ftype_id=ftype,
            src_id=src,
            run_id=run_id,
            feature_id=child_provisional,
            record_ref="child",
            attrs={"version": version},
        )
        return CuratedWriteBatch(
            features=[parent, child],
            relationships=[
                RelationshipWrite(
                    parent_feature_id=parent_provisional,
                    child_feature_id=child_provisional,
                    relationship_kind="spatial_containment",
                    derived_from_ingestion_run_id=run_id,
                    valid_from=datetime.now(UTC),
                )
            ],
        )

    project_backend.apply_curated_write_batch(batch(run, 1))

    run2 = ingestion_run(project_backend)
    applied = project_backend.apply_curated_write_batch(batch(run2, 2))
    by_ref = {row.source_record_ref: row for row in applied["features"]}
    current_parent = by_ref["parent"]
    current_child = by_ref["child"]
    assert current_parent.id != parent_provisional
    assert current_child.id != child_provisional

    [rel] = [
        r
        for r in project_backend.feature_relationship.list_relationships_by_kind(
            relationship_kind="spatial_containment", child_type_slug=""
        )
        if r.child_feature_id == current_child.id
    ]
    assert rel.parent_feature_id == current_parent.id


@pytest.mark.contract
def test_direct_observation_write_to_retired_feature_fails(
    project_backend: Any,
) -> None:
    ftype, src, run = _seed(project_backend)
    [old_feature] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref="a")]
    )
    run2 = ingestion_run(project_backend)
    project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run2, record_ref="b")]
    )

    with pytest.raises(PreconditionFailedError):
        project_backend.observation.write_current_observations(
            [_obs_write(feature_id=old_feature.id, src_id=src, run_id=run2)]
        )


@pytest.mark.contract
def test_observation_scenario_baseline_passthrough(
    project_backend: Any,
) -> None:
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    project_backend.observation.write_current_observations(
        [_obs_write(feature_id=feat.id, src_id=src, run_id=run)]
    )
    sid = project_backend.scenario.create_scenario(
        project_id=project_backend.contract_project_id,
        name="empty",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    rows = project_backend.observation.list_current_observations(
        attribute_key="population_total",
        feature_type_slug="grid_cell",
        scenario_id=sid,
    )
    assert {r.feature_id for r in rows} == {feat.id}


# ---- F11: observation list filters by feature_type_slug (parity) ---------


@pytest.mark.contract
def test_list_current_observations_filters_by_feature_type(
    project_backend: Any,
) -> None:
    """The same attribute_key on two feature types must NOT collide:
    ``list_current_observations`` / ``list_current_values`` return only the
    requested type's rows (DuckDB JOINs on f.type_slug; memory must match,
    or indicators read a cross-type superset on the memory backend only)."""
    ftype_grid, src, run = _seed(project_backend)
    region_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    )
    [grid_feat] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype_grid, src_id=src, run_id=run)]
    )
    [region_feat] = project_backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_ftype.id,
                type_slug="region",
                source_id=src,
                ingestion_run_id=run,
                geometry_wkb_hex=_POLY_WKB_HEX,
                source_record_ref="project_region",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    # Same attribute_key on BOTH feature types, distinct values.
    project_backend.observation.write_current_observations(
        [
            _obs_write(
                feature_id=grid_feat.id,
                src_id=src,
                run_id=run,
                attribute_key="population_total",
                value_numeric=100.0,
            ),
            _obs_write(
                feature_id=region_feat.id,
                src_id=src,
                run_id=run,
                attribute_key="population_total",
                value_numeric=999.0,
            ),
        ]
    )

    grid_rows = project_backend.observation.list_current_observations(
        attribute_key="population_total", feature_type_slug="grid_cell"
    )
    assert {r.feature_id for r in grid_rows} == {grid_feat.id}

    region_rows = project_backend.observation.list_current_observations(
        attribute_key="population_total", feature_type_slug="region"
    )
    assert {r.feature_id for r in region_rows} == {region_feat.id}

    grid_vals = project_backend.observation.list_current_values(
        attribute_key="population_total", feature_type_slug="grid_cell"
    )
    assert grid_vals == {grid_feat.id: 100.0}


def _seed_indicator_value(
    backend: Any,
    *,
    feature_id: Any,
    slug: str,
    value: float | None,
    unit: str | None = None,
) -> None:
    """One-feature convenience over :func:`_seed_indicator_values`."""
    _seed_indicator_values(backend, slug=slug, values=[(feature_id, value)], unit=unit)


def _seed_indicator_values(
    backend: Any,
    *,
    slug: str,
    values: list[tuple[Any, float | None]],
    unit: str | None = None,
    aggregation_method: str | None = None,
) -> None:
    """Give features one succeeded, current, baseline result set for ``slug``.

    One result set for all rows — the slug's ``(fingerprint, scenario, mode)``
    key is unique, so per-feature sets would collide. ``unit`` and
    ``aggregation_method`` are what the pyramid export reads (``block_rule``):
    a ``count`` block takes its largest member, a ``weighted_mean`` one the
    population-weighted mean, and anything else the plain mean. A ``None``
    value seeds a row the exports must treat like ``avg()`` does (excluded from
    the block mean).
    """
    backend.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug=slug,
                    name=slug.title(),
                    version="v1",
                    status="active",
                    computation_kind="direct",
                    implementation_ref=f"ghsci.indicators:{slug}",
                    result_grain="feature",
                    value_type="numeric",
                    unit=unit,
                    aggregation_method=aggregation_method,
                    synced_at=datetime.now(UTC),
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash=f"h-{uuid4().hex[:6]}",
        )
    )
    rs = backend.indicator_result.open_result_set(
        indicator_slug=slug,
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint=f"fp-{slug}",
        code_version="test",
    )
    backend.indicator_result.write_results_and_complete(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feature_id,
                value_type="numeric",
                value_numeric=value,
                # The row model forbids an all-None value triple; a no-value
                # row is encoded as quality_flag='null' (value stays NULL in
                # the pivot, which is the case the block mean must skip).
                quality_flag="ok" if value is not None else "null",
                computed_at=datetime.now(UTC),
            )
            for feature_id, value in values
        ],
        completed_at=datetime.now(UTC),
    )
    published = backend.indicator_result.current_succeeded_sets_by_slug(
        network_mode="walking"
    )
    published[slug] = rs
    backend.indicator_result.publish_generation(
        generation_id=IndicatorResultGenerationId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=rs.config_snapshot_id,
        result_set_ids=[item.id for item in published.values()],
        published_at=datetime.now(UTC),
    )


@pytest.mark.contract
def test_baked_indicator_slugs_lists_numeric_baseline_results(
    project_backend: Any,
) -> None:
    ftype, src, run = _seed(project_backend)
    [feature] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    assert project_backend.feature.baked_indicator_slugs("grid_cell") == ()

    _seed_indicator_value(
        project_backend, feature_id=feature.id, slug="walkability", value=7.5
    )

    assert project_backend.feature.baked_indicator_slugs("grid_cell") == (
        "walkability",
    )
    # A different grain must not pick it up: baking the wrong layer's metric
    # would advertise an attribute its tiles never carry.
    assert project_backend.feature.baked_indicator_slugs("sample_point") == ()


@pytest.mark.contract
def test_baked_indicator_slugs_skip_null_and_retired_values(
    project_backend: Any,
) -> None:
    """Only a non-null value on a CURRENT feature makes a slug bakeable: a
    column that is NULL on every tile feature would advertise a paint the tiles
    cannot carry."""
    import shapely.geometry
    import shapely.wkb

    ftype, src, run = _seed(project_backend)
    retired, kept = project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref="old"),
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref="new"),
        ]
    )
    _seed_indicator_values(
        project_backend, slug="on_retired", values=[(retired.id, 1.0)]
    )
    _seed_indicator_values(project_backend, slug="all_null", values=[(kept.id, None)])
    _seed_indicator_values(project_backend, slug="kept_value", values=[(kept.id, 2.0)])
    # Re-inserting "old" with new geometry retires the feature its value is on.
    project_backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref="old"
            ).model_copy(
                update={
                    "geometry_wkb_hex": shapely.wkb.dumps(
                        shapely.geometry.box(2.0, 2.0, 3.0, 3.0)
                    ).hex()
                }
            )
        ]
    )

    assert project_backend.feature.baked_indicator_slugs("grid_cell") == ("kept_value",)


@pytest.mark.contract
def test_flatgeobuf_export_bakes_indicator_values_as_attributes(
    project_backend: Any, tmp_path: Path
) -> None:
    """The whole point: the value rides in the tile, so the choropleth never
    needs feature-state (maplibre-gl-js#6633)."""
    ftype, src, run = _seed(project_backend)
    [feature] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    _seed_indicator_value(
        project_backend, feature_id=feature.id, slug="walkability", value=7.5
    )
    output = tmp_path / "grid_baked.fgb"

    project_backend.feature.export_layer_flatgeobuf(
        type_slug="grid_cell",
        output_path=output,
        include_indicators=("walkability",),
    )

    assert output.read_bytes().startswith(b"fgb")
    import duckdb as _duckdb

    con = _duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    row = con.execute(
        f"SELECT walkability FROM st_read('{output}')"  # noqa: S608 - tmp path
    ).fetchone()
    assert row is not None
    assert row[0] == pytest.approx(7.5)


@pytest.mark.contract
def test_flatgeobuf_export_aggregates_into_blocks(
    project_backend: Any, tmp_path: Path
) -> None:
    """The overview representation the pyramid archive is built from — and
    until now the one export path with NO coverage on either engine (its only
    caller is the pmtiles builder). Two cells in one Web-Mercator block must
    collapse to one feature keeping a REAL member id, the averaged observation
    on the per-feature scale, and the unioned geometry."""
    ftype, src, run = _seed(project_backend)
    features = project_backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{i}"
            )
            for i in range(2)
        ]
    )
    project_backend.observation.write_current_observations(
        [
            _obs_write(
                feature_id=feature.id, src_id=src, run_id=run, value_numeric=value
            )
            for feature, value in zip(features, (10.0, 30.0), strict=True)
        ]
    )
    output = tmp_path / "grid_blocks.fgb"

    project_backend.feature.export_layer_overviews_flatgeobuf(
        type_slug="grid_cell",
        finest_block_m=1_000_000.0,  # one block swallows both unit squares
        output_paths=[output],
        include_observation="population_total",
    )

    import duckdb as _duckdb

    con = _duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    rows = con.execute(
        f"SELECT id, population_total FROM st_read('{output}')"  # noqa: S608
    ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] in {str(f.id) for f in features}
    assert rows[0][1] == pytest.approx(20.0)


@pytest.mark.contract
def test_pyramid_blocks_population_weight_the_weighted_mean_slugs(
    project_backend: Any, tmp_path: Path
) -> None:
    """Overview blocks average ``aggregation_method='weighted_mean'`` slugs
    over residents.

    Four cells in one block: populations (0, 10, 30, 50); a score_0_100 slug
    valued (100, 0, 100, NULL) and a unit-less slug valued (10, 20, 30, 40).
    The weighted mean is (10*0 + 30*100) / (10 + 30) = 75 — the NULL member is
    excluded from BOTH sums (avg() semantics; its population 50 must not
    dilute), and the pop-0 member contributes nothing. The unit-less slug
    keeps the plain mean 25, in the same export.
    """
    ftype, src, run = _seed(project_backend)
    features = project_backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{i}"
            )
            for i in range(4)
        ]
    )
    project_backend.observation.write_current_observations(
        [
            _obs_write(feature_id=feature.id, src_id=src, run_id=run, value_numeric=pop)
            for feature, pop in zip(features, (0.0, 10.0, 30.0, 50.0), strict=True)
        ]
    )
    _seed_indicator_values(
        project_backend,
        slug="score_a",
        values=[
            (f.id, v) for f, v in zip(features, (100.0, 0.0, 100.0, None), strict=True)
        ],
        aggregation_method="weighted_mean",
    )
    _seed_indicator_values(
        project_backend,
        slug="plain_b",
        values=[
            (f.id, v) for f, v in zip(features, (10.0, 20.0, 30.0, 40.0), strict=True)
        ],
    )
    # The retired unit token alone must select nothing.
    _seed_indicator_values(
        project_backend,
        slug="unit_only_c",
        values=[
            (f.id, v) for f, v in zip(features, (10.0, 20.0, 30.0, 40.0), strict=True)
        ],
        unit="score_0_100",
    )
    output = tmp_path / "grid_weighted.fgb"

    project_backend.feature.export_layer_overviews_flatgeobuf(
        type_slug="grid_cell",
        finest_block_m=1_000_000.0,
        output_paths=[output],
        include_observation="population_total",
        include_indicators=("plain_b", "score_a", "unit_only_c"),
    )

    import duckdb as _duckdb

    con = _duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    rows = con.execute(
        f"SELECT score_a, plain_b, unit_only_c FROM st_read('{output}')"  # noqa: S608
    ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == pytest.approx(75.0)
    assert rows[0][1] == pytest.approx(25.0)
    assert rows[0][2] == pytest.approx(25.0)


@pytest.mark.contract
def test_pyramid_blocks_fall_back_to_plain_mean_without_population(
    project_backend: Any, tmp_path: Path
) -> None:
    """A block whose members carry no (or zero) population cannot be weighted;
    the score column falls back to the plain mean rather than going NULL."""
    ftype, src, run = _seed(project_backend)
    features = project_backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{i}"
            )
            for i in range(2)
        ]
    )
    _seed_indicator_values(
        project_backend,
        slug="score_a",
        values=[(f.id, v) for f, v in zip(features, (100.0, 0.0), strict=True)],
        aggregation_method="weighted_mean",
    )
    output = tmp_path / "grid_weighted_nopop.fgb"

    project_backend.feature.export_layer_overviews_flatgeobuf(
        type_slug="grid_cell",
        finest_block_m=1_000_000.0,
        output_paths=[output],
        include_observation="population_total",
        include_indicators=("score_a",),
    )

    import duckdb as _duckdb

    con = _duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    rows = con.execute(
        f"SELECT score_a FROM st_read('{output}')"  # noqa: S608
    ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == pytest.approx(50.0)


@pytest.mark.contract
def test_overview_levels_average_members_not_blocks(
    project_backend: Any, tmp_path: Path
) -> None:
    """A coarser level aggregates the MEMBERS of its blocks, whatever an engine
    builds it from.

    Three cells near the equator: A and B share a 100 km block, C sits in the
    next one, and all three share the 200 km block above. Averaging the two
    fine blocks instead of the members would give 3.75 rather than 3 for the
    plain slug, 40 rather than 33.3 for the population, and 37.5 rather than 40
    for the weighted slug (populations 10, 30 and 60)."""
    import shapely.geometry
    import shapely.wkb

    ftype, src, run = _seed(project_backend)
    degree_m = 40_075_016.686 / 360  # Web-Mercator metres per degree of longitude
    writes = [
        _feature_write(
            ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{ref}"
        ).model_copy(
            update={
                "geometry_wkb_hex": shapely.wkb.dumps(
                    shapely.geometry.box(
                        x_m / degree_m - 0.005, 0.085, x_m / degree_m + 0.005, 0.095
                    )
                ).hex()
            }
        )
        for ref, x_m in (("a", 10_000.0), ("b", 50_000.0), ("c", 150_000.0))
    ]
    features = project_backend.feature.bulk_insert_features(writes)
    project_backend.observation.write_current_observations(
        [
            _obs_write(feature_id=feature.id, src_id=src, run_id=run, value_numeric=pop)
            for feature, pop in zip(features, (10.0, 30.0, 60.0), strict=True)
        ]
    )
    _seed_indicator_values(
        project_backend,
        slug="plain_b",
        values=[(f.id, v) for f, v in zip(features, (1.0, 2.0, 6.0), strict=True)],
    )
    _seed_indicator_values(
        project_backend,
        slug="score_a",
        values=[(f.id, v) for f, v in zip(features, (100.0, 0.0, 50.0), strict=True)],
        aggregation_method="weighted_mean",
    )
    fine, coarse = tmp_path / "fine.fgb", tmp_path / "coarse.fgb"

    project_backend.feature.export_layer_overviews_flatgeobuf(
        type_slug="grid_cell",
        finest_block_m=100_000.0,
        output_paths=[fine, coarse],
        include_observation="population_total",
        include_indicators=("plain_b", "score_a"),
    )

    import duckdb as _duckdb

    con = _duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")

    def read(path: Path) -> list[tuple[Any, ...]]:
        return con.execute(
            "SELECT id, population_total, plain_b, score_a "  # noqa: S608
            f"FROM st_read('{path}') ORDER BY plain_b"
        ).fetchall()

    ids = sorted(str(f.id) for f in features)
    first_of_ab = min(str(f.id) for f in features[:2])
    fine_rows = read(fine)
    assert [row[0] for row in fine_rows] == [first_of_ab, str(features[2].id)]
    assert fine_rows[0][1:] == pytest.approx((20.0, 1.5, 25.0))
    assert fine_rows[1][1:] == pytest.approx((60.0, 6.0, 50.0))
    [coarse_row] = read(coarse)
    assert coarse_row[0] == ids[0]
    assert coarse_row[1:] == pytest.approx((100.0 / 3, 3.0, 40.0))


@pytest.mark.contract
def test_overview_levels_need_fresh_paths(project_backend: Any, tmp_path: Path) -> None:
    _seed(project_backend)
    taken = tmp_path / "taken.fgb"
    taken.write_bytes(b"")
    with pytest.raises(FileExistsError):
        project_backend.feature.export_layer_overviews_flatgeobuf(
            type_slug="grid_cell",
            finest_block_m=1_000.0,
            output_paths=[tmp_path / "free.fgb", taken],
        )


@pytest.mark.contract
def test_flatgeobuf_export_rejects_an_unsafe_indicator_slug(
    project_backend: Any, tmp_path: Path
) -> None:
    """Slugs become column identifiers in generated SQL, so they are validated
    rather than interpolated on trust."""
    _seed(project_backend)
    with pytest.raises(ValueError, match="invalid indicator slug"):
        project_backend.feature.export_layer_flatgeobuf(
            type_slug="grid_cell",
            output_path=tmp_path / "bad.fgb",
            include_indicators=('x"; DROP TABLE curated.feature; --',),
        )


# ---- GeoParquet export (the analytics lane) -------------------------
#
# The FlatGeobuf export above feeds tippecanoe and is read once. This one
# feeds DuckDB and is read repeatedly, so it promises two things the tile
# export never had to: valid GeoParquet metadata (a reader must type the
# column as geometry without being told), and a deterministic row order (so
# a re-export of unchanged data is byte-identical, and the two engines can
# be compared row for row).


@pytest.mark.contract
def test_geoparquet_export_streams_current_layer(
    project_backend: Any, tmp_path: Path
) -> None:
    """The file is valid GeoParquet: DuckDB types the column as GEOMETRY off
    the `geo` metadata alone, without an `ST_GeomFromWKB` hint from us."""
    import duckdb as _duckdb

    ftype, src, run = _seed(project_backend)
    [feature] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    project_backend.observation.write_current_observations(
        [_obs_write(feature_id=feature.id, src_id=src, run_id=run)]
    )
    output = tmp_path / "grid.parquet"

    project_backend.feature.export_layer_geoparquet(
        type_slug="grid_cell",
        output_path=output,
        include_observation="population_total",
    )

    assert output.read_bytes()[:4] == b"PAR1"
    con = _duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    coltype, fid, pop = con.execute(
        "SELECT typeof(geometry), id, population_total FROM read_parquet(?)",
        [str(output)],
    ).fetchone()
    assert coltype.startswith("GEOMETRY")
    assert fid == str(feature.id)
    assert pop == pytest.approx(100.0)


@pytest.mark.contract
def test_geoparquet_export_writes_its_file_metadata_beside_geo(
    project_backend: Any, tmp_path: Path
) -> None:
    """The snapshot's credits travel in the file: both engines write the pairs
    they are given beside ``geo``, which stays theirs, and refuse a key that is
    not a plain name."""
    ftype, src, run = _seed(project_backend)
    project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    credits = json.dumps([{"attribution": "© OpenStreetMap contributors"}])
    output = tmp_path / "grid.parquet"

    project_backend.feature.export_layer_geoparquet(
        type_slug="grid_cell",
        output_path=output,
        file_metadata={"attribution": credits},
    )

    metadata = pq.read_metadata(output).metadata
    assert json.loads(metadata[b"attribution"]) == json.loads(credits)
    assert json.loads(metadata[b"geo"])["primary_column"] == "geometry"
    for key in ("geo", "Attribution", "a; DROP"):
        with pytest.raises(ValueError, match="metadata key"):
            project_backend.feature.export_layer_geoparquet(
                type_slug="grid_cell",
                output_path=tmp_path / "refused.parquet",
                file_metadata={key: "x"},
            )


@pytest.mark.contract
def test_geoparquet_export_is_ordered_and_byte_stable(
    project_backend: Any, tmp_path: Path
) -> None:
    """The order is the contract, not an accident of scan order: a second
    export of unchanged data must reproduce the first file exactly, which is
    what lets a rebuilt snapshot be compared against its predecessor. These
    cells share one geometry, so the Hilbert index ties and the id decides."""
    ftype, src, run = _seed(project_backend)
    features = project_backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{i}"
            )
            for i in range(5)
        ]
    )
    first = tmp_path / "a.parquet"
    second = tmp_path / "b.parquet"

    project_backend.feature.export_layer_geoparquet(
        type_slug="grid_cell", output_path=first
    )
    project_backend.feature.export_layer_geoparquet(
        type_slug="grid_cell", output_path=second
    )

    assert first.read_bytes() == second.read_bytes()
    import duckdb as _duckdb

    con = _duckdb.connect()
    ids = [
        r[0]
        for r in con.execute("SELECT id FROM read_parquet(?)", [str(first)]).fetchall()
    ]
    assert ids == sorted(str(f.id) for f in features)


@pytest.mark.contract
def test_geoparquet_export_is_geoparquet_2_in_hilbert_order(
    project_backend: Any, tmp_path: Path
) -> None:
    """Both editions write the layer through one writer: exactly one `geo`
    key, the native GEOMETRY type in OGC:CRS84, zstd, rows in Hilbert order,
    and GDAL opens the file. The ids are pinned row by row across a 4 x 4 grid,
    so a file still written in id order fails the Hilbert walk."""
    import shapely
    from shapely.geometry import box

    from tests._support.geoparquet import (
        assert_geoparquet,
        assert_hilbert_order,
        grid_cell_order,
    )

    ftype, src, run = _seed(project_backend)
    cells = [(i, j) for j in range(4) for i in range(4)]
    project_backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{i}-{j}"
            ).model_copy(
                update={
                    "id": FeatureId(UUID(f"00000000-0000-7000-8000-{n:012d}")),
                    "geometry_wkb_hex": shapely.to_wkb(
                        box(10 + i, 45 + j, 11 + i, 46 + j), hex=True
                    ),
                }
            )
            for n, (i, j) in enumerate(cells)
        ]
    )
    output = tmp_path / "grid.parquet"

    project_backend.feature.export_layer_geoparquet(
        type_slug="grid_cell", output_path=output
    )

    assert_geoparquet(output, rows=len(cells))
    assert_hilbert_order(grid_cell_order(output, side=4))


@pytest.mark.contract
def test_baked_values_stop_at_the_indicator_scope(
    project_backend: Any, tmp_path: Path
) -> None:
    """Tiles carry exactly what ``/values`` serves. Indicators compute over the
    buffered region, so a cell outside the reporting scope has a value; baked,
    it would paint a cell the legend never classified, and pull its overview
    block's average toward it."""
    ftype, src, run = _seed(project_backend)
    inside, outside = project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref=ref)
            for ref in ("inside", "outside")
        ]
    )
    _seed_indicator_values(
        project_backend,
        slug="walkability",
        values=[(inside.id, 7.5), (outside.id, 3.0)],
    )
    native = tmp_path / "grid_scoped.parquet"
    blocks = tmp_path / "grid_scoped_blocks.fgb"

    project_backend.feature.export_layer_geoparquet(
        type_slug="grid_cell",
        output_path=native,
        include_indicators=("walkability",),
        indicator_scope={inside.id},
    )
    project_backend.feature.export_layer_overviews_flatgeobuf(
        type_slug="grid_cell",
        finest_block_m=1_000_000.0,  # one block swallows both cells
        output_paths=[blocks],
        include_indicators=("walkability",),
        indicator_scope={inside.id},
    )

    import duckdb as _duckdb

    con = _duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    values = dict(
        con.execute(
            "SELECT id, walkability FROM read_parquet(?)", [str(native)]
        ).fetchall()
    )
    assert values[str(inside.id)] == pytest.approx(7.5)
    assert values[str(outside.id)] is None
    [(block_value,)] = con.execute(
        f"SELECT walkability FROM st_read('{blocks}')"  # noqa: S608 - tmp path
    ).fetchall()
    assert block_value == pytest.approx(7.5)


@pytest.mark.contract
def test_geoparquet_export_bakes_indicator_values(
    project_backend: Any, tmp_path: Path
) -> None:
    ftype, src, run = _seed(project_backend)
    [feature] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run)]
    )
    _seed_indicator_value(
        project_backend, feature_id=feature.id, slug="walkability", value=7.5
    )
    output = tmp_path / "grid_baked.parquet"

    project_backend.feature.export_layer_geoparquet(
        type_slug="grid_cell",
        output_path=output,
        include_indicators=("walkability",),
    )

    import duckdb as _duckdb

    row = (
        _duckdb.connect()
        .execute("SELECT walkability FROM read_parquet(?)", [str(output)])
        .fetchone()
    )
    assert row is not None
    assert row[0] == pytest.approx(7.5)


@pytest.mark.contract
def test_geoparquet_export_refuses_to_overwrite(
    project_backend: Any, tmp_path: Path
) -> None:
    _seed(project_backend)
    output = tmp_path / "taken.parquet"
    output.write_bytes(b"")

    with pytest.raises(FileExistsError):
        project_backend.feature.export_layer_geoparquet(
            type_slug="grid_cell", output_path=output
        )


@pytest.mark.contract
def test_geoparquet_export_rejects_network_and_unsafe_slugs(
    project_backend: Any, tmp_path: Path
) -> None:
    """`network` is snapshot-by-reference — its geometry is already an
    immutable GeoParquet artifact, so copying it per generation is refused
    rather than silently duplicated. Slugs become column identifiers, so they
    are validated rather than interpolated on trust."""
    _seed(project_backend)
    with pytest.raises(ValueError, match="network is not exported"):
        project_backend.feature.export_layer_geoparquet(
            type_slug="network", output_path=tmp_path / "net.parquet"
        )
    with pytest.raises(ValueError, match="invalid indicator slug"):
        project_backend.feature.export_layer_geoparquet(
            type_slug="grid_cell",
            output_path=tmp_path / "bad.parquet",
            include_indicators=('x"; DROP TABLE curated.feature; --',),
        )


@pytest.mark.contract
def test_long_table_exports_stream_current_rows(
    project_backend: Any, tmp_path: Path
) -> None:
    """The snapshot's long tables. Long rather than pivoted because attribute
    keys are open-ended: a wide file would change shape between generations.
    Ordering is part of the contract — a re-export of unchanged data is
    byte-identical. They carry no geometry, so they keep their natural keys'
    order rather than the layers' Hilbert order."""
    from ghsci.storage.duckdb.spatial_session import spatial_session
    from tests._support.geoparquet import codecs

    ftype, src, run = _seed(project_backend)
    features = project_backend.feature.bulk_insert_features(
        [
            _feature_write(
                ftype_id=ftype, src_id=src, run_id=run, record_ref=f"cell-{i}"
            )
            for i in range(3)
        ]
    )
    project_backend.observation.write_current_observations(
        [
            _obs_write(
                feature_id=feature.id, src_id=src, run_id=run, value_numeric=value
            )
            for feature, value in zip(features, (1.0, 2.0, 3.0), strict=True)
        ]
    )
    _seed_indicator_value(
        project_backend, feature_id=features[0].id, slug="walkability", value=9.0
    )
    obs_out = tmp_path / "observations.parquet"
    res_out = tmp_path / "indicator_results.parquet"

    project_backend.observation.export_current_observations_parquet(output_path=obs_out)
    project_backend.indicator_result.export_current_results_parquet(output_path=res_out)

    with spatial_session() as con:
        obs = con.execute(
            "SELECT feature_id, attribute_key, value_numeric FROM read_parquet(?)",
            [str(obs_out)],
        ).fetchall()
        res = con.execute(
            "SELECT feature_id, indicator_slug, network_mode, value_numeric "
            "FROM read_parquet(?)",
            [str(res_out)],
        ).fetchall()

    assert {r[0] for r in obs} == {str(f.id) for f in features}
    assert {r[1] for r in obs} == {"population_total"}
    assert sorted(r[2] for r in obs) == [1.0, 2.0, 3.0]
    # Sorted as written, not re-sorted here.
    assert obs == sorted(obs, key=lambda r: (r[1], r[0]))
    assert {r[1] for r in res} == {"walkability"}
    assert res == sorted(res, key=lambda r: (r[1], r[2], r[0]))
    assert [r[3] for r in res] == [pytest.approx(9.0)]
    assert codecs(obs_out) == codecs(res_out) == {"ZSTD"}


@pytest.mark.contract
def test_long_table_exports_write_a_file_even_when_empty(
    project_backend: Any, tmp_path: Path
) -> None:
    """ "No rows" and "not built" must not look alike: a reader that finds no
    file concludes the snapshot is incomplete, so an empty result still writes
    a schema-only file."""
    from ghsci.storage.duckdb.spatial_session import spatial_session

    _seed(project_backend)
    obs_out = tmp_path / "observations.parquet"
    res_out = tmp_path / "indicator_results.parquet"

    project_backend.observation.export_current_observations_parquet(output_path=obs_out)
    project_backend.indicator_result.export_current_results_parquet(output_path=res_out)

    assert obs_out.is_file() and res_out.is_file()
    with spatial_session() as con:
        for path, column in ((obs_out, "attribute_key"), (res_out, "indicator_slug")):
            rows = con.execute(
                f"SELECT {column} FROM read_parquet(?)",  # noqa: S608 - literal
                [str(path)],
            ).fetchall()
            assert rows == []


@pytest.mark.contract
def test_bulk_upsert_retires_by_feature_and_key_across_many_rows(
    project_backend: Any,
) -> None:
    """A rewrite of one key past the old 1,000-id chunks: unchanged values keep
    their rows, changed ones are replaced, and the cells' other key stays."""
    ftype, src, run = _seed(project_backend)
    feats = project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref=f"c{i}")
            for i in range(1500)
        ]
    )
    obs = project_backend.observation

    def writes(key: str, value: Any) -> list[ObservationWrite]:
        return [
            _obs_write(
                feature_id=f.id,
                src_id=src,
                run_id=run,
                attribute_key=key,
                value_numeric=value(i),
            )
            for i, f in enumerate(feats)
        ]

    first_a = written_rows(obs, writes("a", float))
    first_b = written_rows(obs, writes("b", float))
    second = written_rows(
        obs, writes("a", lambda i: float(i) + (1000.0 if i < 700 else 0.0))
    )

    assert [(r.feature_id, r.attribute_key) for r in second] == [
        (f.id, "a") for f in feats
    ]
    current_a = {
        r.feature_id: r
        for r in obs.list_current_observations(
            attribute_key="a", feature_type_slug="grid_cell"
        )
    }
    assert len(current_a) == 1500
    for i, (f, old) in enumerate(zip(feats, first_a, strict=True)):
        row = current_a[f.id]
        if i < 700:
            assert row.id != old.id and row.value_numeric == i + 1000.0
        else:
            assert row.id == old.id and row.value_numeric == float(i)
    current_b = obs.list_current_observations(
        attribute_key="b", feature_type_slug="grid_cell"
    )
    assert {r.id for r in current_b} == {r.id for r in first_b}


@pytest.mark.contract
def test_observations_read_by_id_after_retire(project_backend: Any) -> None:
    """Rows a step wrote stay readable by id after a later step retired them."""
    ftype, src, run = _seed(project_backend)
    feats = project_backend.feature.bulk_insert_features(
        [
            _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref=f"c{i}")
            for i in range(3)
        ]
    )
    obs = project_backend.observation
    old_ids = obs.write_current_observations(
        [
            _obs_write(feature_id=f.id, src_id=src, run_id=run, value_numeric=1.0)
            for f in feats
        ]
    )
    obs.write_current_observations(
        [
            _obs_write(feature_id=f.id, src_id=src, run_id=run, value_numeric=2.0)
            for f in feats
        ]
    )
    rows = obs.list_observations_by_ids(old_ids)
    assert [str(r.id) for r in rows] == old_ids
    assert [r.feature_id for r in rows] == [f.id for f in feats]
    assert all(r.is_current is False and r.value_numeric == 1.0 for r in rows)


def test_an_unknown_observation_id_is_refused(project_backend: Any) -> None:
    """Every backend refuses an id it does not hold, rather than return fewer rows
    than asked and shift the rest out of the caller's order."""
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features(
        [_feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref="c0")]
    )
    obs = project_backend.observation
    [known] = obs.write_current_observations(
        [_obs_write(feature_id=feat.id, src_id=src, run_id=run, value_numeric=1.0)]
    )
    unknown = str(uuid4())
    with pytest.raises(KeyError, match=unknown):
        obs.list_observations_by_ids([unknown, known])
