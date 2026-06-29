"""Unit tests for the ingestion Filter phase (`loaders/filters.py`)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from ghsci.loaders.filters import ThresholdFilter, apply_filters
from ghsci.loaders.types import CuratedWriteBatch
from ghsci.settings.threshold import Threshold
from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_SRC = DataSourceId(uuid4())
_RUN = IngestionRunId(uuid4())
_FT = FeatureTypeId(uuid4())


def _feature(fid: FeatureId, pop: float | None) -> FeatureWrite:
    attrs = {} if pop is None else {"population_total": pop}
    return FeatureWrite(
        id=fid,
        feature_type_id=_FT,
        type_slug="grid_cell",
        source_id=_SRC,
        ingestion_run_id=_RUN,
        geometry_wkb_hex="00",
        source_record_ref=str(fid),
        attributes_json=attrs,
        valid_from=_NOW,
    )


def _obs(fid: FeatureId, v: float) -> ObservationWrite:
    return ObservationWrite(
        feature_id=fid,
        source_id=_SRC,
        ingestion_run_id=_RUN,
        attribute_key="population_total",
        value_type="numeric",
        value_numeric=v,
        valid_from=_NOW,
    )


def _rel(parent: FeatureId, child: FeatureId) -> RelationshipWrite:
    return RelationshipWrite(
        parent_feature_id=parent,
        child_feature_id=child,
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=_RUN,
        valid_from=_NOW,
    )


def _batch() -> tuple[CuratedWriteBatch, FeatureId, FeatureId]:
    keep, drop = FeatureId(uuid4()), FeatureId(uuid4())
    region = FeatureId(uuid4())
    batch = CuratedWriteBatch(
        features=[_feature(keep, 5.0), _feature(drop, 0.4)],
        observations=[_obs(keep, 5.0), _obs(drop, 0.4)],
        relationships=[_rel(region, keep), _rel(region, drop)],
    )
    return batch, keep, drop


def test_disabled_threshold_keeps_everything() -> None:
    batch, _, _ = _batch()
    out = apply_filters(batch, [ThresholdFilter("population_total", Threshold())])
    assert out is batch  # untouched, same object


def test_enabled_threshold_drops_feature_and_cascades() -> None:
    batch, keep, drop = _batch()
    out = apply_filters(
        batch,
        [ThresholdFilter("population_total", Threshold(enabled=True, value=1.0))],
    )
    assert [f.id for f in out.features] == [keep]
    assert [o.feature_id for o in out.observations] == [keep]
    # the relationship pointing at the dropped child is gone too
    assert [r.child_feature_id for r in out.relationships] == [keep]


def test_round_value_keeps_point_six() -> None:
    batch, keep, drop = _batch()  # drop has pop 0.4 → round(0.4)=0 < 1 → dropped
    out = apply_filters(
        batch,
        [
            ThresholdFilter(
                "population_total", Threshold(enabled=True, value=1.0), round_value=True
            )
        ],
    )
    assert {f.id for f in out.features} == {keep}


def test_missing_attribute_keeps_feature() -> None:
    fid = FeatureId(uuid4())
    batch = CuratedWriteBatch(features=[_feature(fid, None)])
    out = apply_filters(
        batch,
        [ThresholdFilter("population_total", Threshold(enabled=True, value=1.0))],
    )
    assert [f.id for f in out.features] == [fid]


def test_on_missing_drop_removes_feature_without_attribute() -> None:
    fid = FeatureId(uuid4())
    batch = CuratedWriteBatch(
        features=[_feature(fid, None)], observations=[_obs(fid, 0.0)]
    )
    out = apply_filters(
        batch,
        [
            ThresholdFilter(
                "population_total",
                Threshold(enabled=True, value=1.0, on_missing="drop"),
            )
        ],
    )
    assert out.features == []
    assert out.observations == []  # cascade drops the orphaned observation too


def test_all_features_dropped_empties_cascade() -> None:
    region = FeatureId(uuid4())
    a, b = FeatureId(uuid4()), FeatureId(uuid4())
    batch = CuratedWriteBatch(
        features=[_feature(a, 0.4), _feature(b, 0.0)],
        observations=[_obs(a, 0.4), _obs(b, 0.0)],
        relationships=[_rel(region, a), _rel(region, b)],
    )
    out = apply_filters(
        batch,
        [ThresholdFilter("population_total", Threshold(enabled=True, value=1.0))],
    )
    assert out.features == []
    assert out.observations == []
    assert out.relationships == []


def test_no_filters_is_noop() -> None:
    batch, _, _ = _batch()
    assert apply_filters(batch, []) is batch
