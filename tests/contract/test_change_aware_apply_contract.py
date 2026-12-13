"""A re-apply writes only what changed.

Every re-run of a loader used to retire and re-insert all of its observations
and relationships, even identical ones: new ids, new lineage rows, a bumped
generation (so every indicator downstream recomputed too), and on London about
two million new row versions per run. An identical row is now kept, with its
id and the run that wrote it; only a row that differs is re-issued.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import shapely

from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
    ColumnarObservations,
    ColumnarRelationships,
)
from ghsci.storage.ids import FeatureId
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.observations import written_rows
from tests.contract.test_sample_point_loader_contract import (
    _seed_sample_point_feature_type_and_source,
)

_WKB = bytes(shapely.to_wkb(shapely.Point(0, 0), hex=False))
_CELLS = 5


def _batch(
    ctx: dict[str, Any],
    run: Any,
    *,
    values: list[float] | None = None,
    lineage: list[dict[str, Any]] | None = None,
    parents: list[FeatureId] | None = None,
) -> ColumnarCuratedBatch:
    valid_from = datetime.now(UTC)
    n = _CELLS
    return ColumnarCuratedBatch(
        features=ColumnarFeatures(
            ids=ctx["cells"],
            geometry_wkb=[_WKB] * n,
            source_record_ref=[f"cell{i}" for i in range(n)],
            attributes_json=[{}] * n,
            feature_type_id=ctx["feature_type"].id,
            type_slug="sample_point",
            source_id=ctx["source"].id,
            ingestion_run_id=run,
            valid_from=valid_from,
        ),
        observations=ColumnarObservations(
            feature_idx=np.arange(n, dtype=np.int64),
            value_numeric=values or [float(i) for i in range(n)],
            quality_flag=["ok"] * n,
            lineage_json=lineage or [{"allocation_id": "a"}] * n,
            attribute_key="population_total",
            unit="persons",
            source_id=ctx["source"].id,
            ingestion_run_id=run,
            valid_from=valid_from,
        ),
        relationships=ColumnarRelationships(
            parent_ids=parents or [ctx["region"]] * n,
            child_idx=np.arange(n, dtype=np.int64),
            relationship_kind="spatial_containment",
            derived_from_ingestion_run_id=run,
            valid_from=valid_from,
        ),
    )


def _seed(backend: Any) -> dict[str, Any]:
    feature_type, source = _seed_sample_point_feature_type_and_source(backend)
    # The parents get a source of their own: the cells' re-applies come from
    # new runs, and a same-source feature missing from a batch is an orphan the
    # apply retires.
    parent_source = backend.source_catalog.register_or_get_source(
        slot_name="change_aware_parents",
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader="contract",
        upstream_version="v1",
        preset_id=None,
        citation={"title": "T", "attribution": "A", "license": "CC0-1.0"},
    )
    ctx: dict[str, Any] = {
        "feature_type": feature_type,
        "source": source,
        "region": FeatureId(uuid4()),
        "other_region": FeatureId(uuid4()),
        "cells": [FeatureId(uuid4()) for _ in range(_CELLS)],
    }
    backend.apply_curated_write_batch(
        ColumnarCuratedBatch(
            features=ColumnarFeatures(
                ids=[ctx["region"], ctx["other_region"]],
                geometry_wkb=[_WKB, _WKB],
                source_record_ref=["region", "other_region"],
                attributes_json=[{}, {}],
                feature_type_id=feature_type.id,
                type_slug="sample_point",
                source_id=parent_source.id,
                ingestion_run_id=ingestion_run(backend),
                valid_from=datetime.now(UTC) - timedelta(days=1),
            )
        )
    )
    return ctx


def _state(backend: Any) -> dict[str, Any]:
    observations = backend.observation.list_current_observations(
        attribute_key="population_total", feature_type_slug="sample_point"
    )
    edges = backend.feature_relationship.list_relationships_by_kind(
        relationship_kind="spatial_containment", child_type_slug="sample_point"
    )
    return {
        "observations": {str(o.feature_id): str(o.id) for o in observations},
        "edges": {str(e.child_feature_id): str(e.id) for e in edges},
        "observation_digest": backend.observation.digest_current_observations(
            attribute_key="population_total", feature_type_slug="sample_point"
        ),
        "edge_digest": backend.feature_relationship.digest_current_relationship_lineage(
            relationship_kind="spatial_containment", child_type_slug="sample_point"
        ),
    }


def test_identical_reapply_keeps_every_row(backend_kind: str, tmp_path: Path) -> None:
    with open_backend(backend_kind, tmp_path / "same") as b:
        backend = open_project(b).backend
        ctx = _seed(backend)
        backend.apply_curated_write_batch(_batch(ctx, ingestion_run(backend)))
        before = _state(backend)

        applied = backend.apply_curated_write_batch(_batch(ctx, ingestion_run(backend)))

        assert _state(backend) == before
        # The kept rows still come back, under their stored ids: the sample
        # point loader reads cell population from the applied observations.
        assert {str(o.feature_id): str(o.id) for o in applied["observations"]} == (
            before["observations"]
        )
        assert {
            str(e.child_feature_id): str(e.id) for e in applied["relationships"]
        } == (before["edges"])


def test_mixed_int_and_float_values_apply(backend_kind: str, tmp_path: Path) -> None:
    """A rounded population grid emits ``int`` counts and ``0.0`` for a NoData
    cell under ``nodata_policy="zero"`` (WorldPop): psycopg refused the mixed
    list ("cannot dump lists of mixed types; got: float, int")."""
    with open_backend(backend_kind, tmp_path / "mixed") as b:
        backend = open_project(b).backend
        ctx = _seed(backend)
        values: list[Any] = [0.0, 1, 2, 0.0, 4]
        backend.apply_curated_write_batch(
            _batch(ctx, ingestion_run(backend), values=values)
        )
        before = _state(backend)

        backend.apply_curated_write_batch(
            _batch(ctx, ingestion_run(backend), values=[float(v) for v in values])
        )

        assert _state(backend) == before
        stored = backend.observation.list_current_observations(
            attribute_key="population_total", feature_type_slug="sample_point"
        )
        assert sorted(o.value_numeric for o in stored) == [0.0, 0.0, 1.0, 2.0, 4.0]


def test_changed_value_reissues_only_that_observation(
    backend_kind: str, tmp_path: Path
) -> None:
    with open_backend(backend_kind, tmp_path / "value") as b:
        backend = open_project(b).backend
        ctx = _seed(backend)
        backend.apply_curated_write_batch(_batch(ctx, ingestion_run(backend)))
        before = _state(backend)

        values = [float(i) for i in range(_CELLS)]
        values[2] = 99.0
        backend.apply_curated_write_batch(
            _batch(ctx, ingestion_run(backend), values=values)
        )

        after = _state(backend)
        changed = str(ctx["cells"][2])
        assert after["observations"][changed] != before["observations"][changed]
        assert {k: v for k, v in after["observations"].items() if k != changed} == {
            k: v for k, v in before["observations"].items() if k != changed
        }
        assert after["observation_digest"] != before["observation_digest"]
        assert after["edges"] == before["edges"]
        assert after["edge_digest"] == before["edge_digest"]


def test_changed_lineage_reissues_the_observation(
    backend_kind: str, tmp_path: Path
) -> None:
    with open_backend(backend_kind, tmp_path / "lineage") as b:
        backend = open_project(b).backend
        ctx = _seed(backend)
        backend.apply_curated_write_batch(_batch(ctx, ingestion_run(backend)))
        before = _state(backend)

        lineage = [{"allocation_id": "a"}] * _CELLS
        lineage[1] = {"allocation_id": "b"}
        backend.apply_curated_write_batch(
            _batch(ctx, ingestion_run(backend), lineage=lineage)
        )

        changed = str(ctx["cells"][1])
        after = _state(backend)
        assert after["observations"][changed] != before["observations"][changed]
        assert (
            sum(
                after["observations"][k] != v for k, v in before["observations"].items()
            )
            == 1
        )


def test_changed_parent_reissues_only_that_edge(
    backend_kind: str, tmp_path: Path
) -> None:
    with open_backend(backend_kind, tmp_path / "parent") as b:
        backend = open_project(b).backend
        ctx = _seed(backend)
        backend.apply_curated_write_batch(_batch(ctx, ingestion_run(backend)))
        before = _state(backend)

        parents = [ctx["region"]] * _CELLS
        parents[3] = ctx["other_region"]
        backend.apply_curated_write_batch(
            _batch(ctx, ingestion_run(backend), parents=parents)
        )

        after = _state(backend)
        changed = str(ctx["cells"][3])
        assert after["edges"][changed] != before["edges"][changed]
        assert {k: v for k, v in after["edges"].items() if k != changed} == {
            k: v for k, v in before["edges"].items() if k != changed
        }
        assert after["observations"] == before["observations"]


def test_row_path_keeps_identical_observations_and_edges(
    backend_kind: str, tmp_path: Path
) -> None:
    """The row-form writes follow the same rule: an identical observation or
    edge written again, by a new run, keeps its row."""
    from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
    from ghsci.storage.interfaces.observation import ObservationWrite

    with open_backend(backend_kind, tmp_path / "rows") as b:
        backend = open_project(b).backend
        ctx = _seed(backend)
        now = datetime.now(UTC)
        observation = ObservationWrite(
            feature_id=ctx["other_region"],
            source_id=ctx["source"].id,
            ingestion_run_id=ingestion_run(backend),
            attribute_key="population_total",
            value_type="numeric",
            value_numeric=7.0,
            unit="persons",
            lineage_json={"allocation_id": "a"},
            valid_from=now,
        )
        containment = RelationshipWrite(
            parent_feature_id=ctx["region"],
            child_feature_id=ctx["other_region"],
            relationship_kind="spatial_containment",
            derived_from_ingestion_run_id=ingestion_run(backend),
            valid_from=now,
        )
        proximity = RelationshipWrite(
            parent_feature_id=ctx["region"],
            child_feature_id=ctx["other_region"],
            relationship_kind="euclidean_proximity",
            relationship_metric="euclidean",
            distance_m=10.0,
            derived_from_ingestion_run_id=ingestion_run(backend),
            valid_from=now,
        )
        observations = backend.observation
        edges = backend.feature_relationship
        for write, upsert in (
            (observation, lambda w: written_rows(observations, w)),
            (containment, edges.bulk_upsert_current_relationships),
            (proximity, edges.bulk_upsert_current_relationships),
        ):
            [first] = upsert([write])
            run_field = (
                "ingestion_run_id"
                if isinstance(write, ObservationWrite)
                else "derived_from_ingestion_run_id"
            )
            [again] = upsert(
                [write.model_copy(update={run_field: ingestion_run(backend)})]
            )
            assert again.id == first.id, write
