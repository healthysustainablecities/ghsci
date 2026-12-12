"""Tier 3 — a row batch retires exactly the dependents of what it retired.

The row path (``storage.curated_batch.apply_row_batch``) used to follow its
feature write with two whole-database anti-joins: every current observation and
relationship whose feature was not current. Their cost grew with the project's
history, not the batch, and a region or POI batch of a few rows paid for a whole
city. It now retires the dependents of the ids this batch retired, as the
columnar apply does. Pinned on both engines: after a batch that changes one
feature and orphans two, the whole-database sweeps find nothing left to retire,
and nothing that depends on a feature still current was touched.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ghsci.loaders.types import CuratedWriteBatch
from ghsci.storage.ids import DataSourceId, FeatureId, FeatureTypeId, IngestionRunId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import ingestion_run, open_backend, open_project

_SQUARE = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"
_OTHER_SQUARE = "010300000001000000050000000000000000000000000000000000000000000000000000400000000000000000000000000000004000000000000000400000000000000000000000000000004000000000000000000000000000000000"


@pytest.fixture
def backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _feature(
    ftype: FeatureTypeId, src: DataSourceId, run: IngestionRunId, ref: str, wkb: str
) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype,
        type_slug="cell",
        source_id=src,
        ingestion_run_id=run,
        geometry_wkb_hex=wkb,
        source_record_ref=ref,
        valid_from=datetime.now(UTC),
    )


def _current_observation_features(backend: Any) -> set[FeatureId]:
    return {
        o.feature_id
        for o in backend.observation.list_current_observations(
            attribute_key="population_total", feature_type_slug="cell"
        )
    }


def _current_edges(backend: Any) -> set[tuple[FeatureId, FeatureId]]:
    return {
        (r.parent_feature_id, r.child_feature_id)
        for r in backend.feature_relationship.list_relationships_by_kind(
            relationship_kind="spatial_containment", child_type_slug=""
        )
    }


@pytest.mark.contract
def test_a_row_batch_retires_the_dependents_of_what_it_retired(backend: Any) -> None:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="cell", name="Cell", geometry_family="polygon"
    ).id
    src = backend.source_catalog.register_or_get_source(
        slot_name="cells",
        provider="x",
        storage_type="vector",
        integration_role="custom",
        loader="cells",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    ).id
    first = ingestion_run(backend)
    a, b, c, d = backend.feature.bulk_insert_features(
        [_feature(ftype, src, first, ref, _SQUARE) for ref in "abcd"]
    )
    backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=f.id,
                source_id=src,
                ingestion_run_id=first,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=1.0,
                valid_from=datetime.now(UTC),
            )
            for f in (a, b, c, d)
        ]
    )
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=parent.id,
                child_feature_id=child.id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=first,
                valid_from=datetime.now(UTC),
            )
            for parent, child in ((a, c), (b, d))
        ]
    )

    # A later run: ``a`` as it was, ``b`` with another geometry (its row is
    # replaced), ``c`` and ``d`` gone (orphans of the re-apply).
    second = ingestion_run(backend)
    backend.apply_curated_write_batch(
        CuratedWriteBatch(
            features=[
                _feature(ftype, src, second, "a", _SQUARE),
                _feature(ftype, src, second, "b", _OTHER_SQUARE),
            ]
        )
    )

    assert _current_observation_features(backend) == {a.id}
    assert _current_edges(backend) == set()
    # Nothing left for the whole-database sweeps: the scoped one caught it all.
    assert backend.observation.retire_current_for_retired_features() == 0
    assert backend.feature_relationship.retire_current_for_retired_features() == 0


@pytest.mark.contract
def test_apply_features_names_the_rows_it_retired(backend: Any) -> None:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="cell", name="Cell", geometry_family="polygon"
    ).id
    src = backend.source_catalog.register_or_get_source(
        slot_name="cells",
        provider="x",
        storage_type="vector",
        integration_role="custom",
        loader="cells",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    ).id
    first = ingestion_run(backend)
    a, b, c = backend.feature.bulk_insert_features(
        [_feature(ftype, src, first, ref, _SQUARE) for ref in "abc"]
    )
    second = ingestion_run(backend)
    rows, retired = backend.feature.apply_features(
        [
            _feature(ftype, src, second, "a", _SQUARE),
            _feature(ftype, src, second, "b", _OTHER_SQUARE),
        ]
    )

    assert rows[0].id == a.id, "unchanged: kept, not retired"
    assert sorted(retired) == sorted([str(b.id), str(c.id)])


@pytest.mark.contract
def test_applied_observations_are_read_when_asked(
    backend: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row batch's saved observations are read back only when a downstream loader
    asks for them, once."""
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="cell", name="Cell", geometry_family="polygon"
    ).id
    src = backend.source_catalog.register_or_get_source(
        slot_name="cells",
        provider="x",
        storage_type="vector",
        integration_role="custom",
        loader="cells",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": [],
        },
    ).id
    run = ingestion_run(backend)
    feats = backend.feature.bulk_insert_features(
        [_feature(ftype, src, run, ref, _SQUARE) for ref in "abc"]
    )
    observations = [
        ObservationWrite(
            feature_id=f.id,
            source_id=src,
            ingestion_run_id=run,
            attribute_key=key,
            value_type="numeric",
            value_numeric=float(i),
            valid_from=datetime.now(UTC),
        )
        for i, (f, key) in enumerate((f, k) for f in feats for k in ("x", "y"))
    ]
    calls: list[int] = []
    read = backend.observation.list_observations_by_ids

    def spy(ids: Any) -> Any:
        calls.append(1)
        return read(ids)

    monkeypatch.setattr(backend.observation, "list_observations_by_ids", spy)
    applied = backend.apply_curated_write_batch(
        CuratedWriteBatch(observations=observations)
    )
    assert calls == []
    rows = applied["observations"]
    assert [(r.feature_id, r.attribute_key, r.value_numeric) for r in rows] == [
        (w.feature_id, w.attribute_key, w.value_numeric) for w in observations
    ]
    assert all(r.is_current for r in rows)
    assert len(calls) == 1
    assert applied["observations"] is rows
    assert len(calls) == 1
