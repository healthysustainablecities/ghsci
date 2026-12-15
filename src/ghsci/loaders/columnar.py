"""Columnar curated-write batches — plan P5 (decision D3, stage 2).

The metro-scale raster-grid strategies and sample-point street walk emit
millions of rows whose only production
consumer is the storage layer's Arrow bulk insert. Building three pydantic
models per row just to read their attributes back out is ~70 % of stage-1
emit cost and the dominant RSS term. This module is the columnar contract
between those loaders and the runner/storage:

- ``ColumnarFeatures`` / ``ColumnarObservations`` / ``ColumnarRelationships``
  hold per-row values as parallel lists/arrays, with batch-uniform values
  (feature type, source, run id, timestamps, units…) stored ONCE as scalars.
- ``ColumnarCuratedBatch`` is what a loader's ``derive_columnar`` returns.
  ``materialize()`` produces the exact ``CuratedWriteBatch`` the stage-1
  row emit produced — same objects field-for-field — so ``derive()`` keeps
  its historical row contract for tests and direct callers, and parity
  between the two forms is definitional, not re-implemented.
- ``apply_filters_columnar`` mirrors ``loaders.filters.apply_filters``
  (ThresholdFilter semantics) over the columnar form, cascading dropped
  features to their observations/relationships exactly like the row version.

Scope note: this is deliberately NOT a general replacement for
``CuratedWriteBatch`` — only uniform single-feature-type batches use it,
which is precisely the metro-scale shape. Everything else keeps rows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np

from ghsci.loaders.filters import FeatureFilter, FilterIdentity
from ghsci.loaders.types import CuratedWriteBatch
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipWrite,
)
from ghsci.storage.interfaces.loader_manifest import RequiredArtifact
from ghsci.storage.interfaces.observation import (
    ObservationWrite,
    QualityFlag,
    ValueType,
)


@dataclass
class ColumnarFeatures:
    """One curated feature per index; geometries are canonical binary WKB."""

    ids: list[Any]
    """Provisional (deterministic uuid5) feature ids, one per row."""

    geometry_wkb: Sequence[bytes]
    source_record_ref: list[str]
    attributes_json: Sequence[dict[str, Any]]

    feature_type_id: Any
    type_slug: str
    source_id: Any
    ingestion_run_id: Any
    valid_from: datetime
    name: str | None = None
    """Uniform name (both hot loaders emit None)."""

    def __post_init__(self) -> None:
        if not all(isinstance(value, bytes) for value in self.geometry_wkb):
            raise TypeError("ColumnarFeatures.geometry_wkb requires binary WKB bytes")

    def __len__(self) -> int:
        return len(self.ids)

    def to_writes(self) -> list[FeatureWrite]:
        return [
            FeatureWrite(
                id=self.ids[i],
                feature_type_id=self.feature_type_id,
                type_slug=self.type_slug,
                source_id=self.source_id,
                ingestion_run_id=self.ingestion_run_id,
                geometry_wkb_hex=self.geometry_wkb[i].hex().upper(),
                name=self.name,
                source_record_ref=self.source_record_ref[i],
                attributes_json=self.attributes_json[i],
                valid_from=self.valid_from,
            )
            for i in range(len(self.ids))
        ]


@dataclass
class ColumnarObservations:
    """One observation per index, attached to ``features[feature_idx[i]]``."""

    feature_idx: np.ndarray
    value_numeric: list[float | None]
    quality_flag: list[QualityFlag]
    lineage_json: list[dict[str, Any]]

    attribute_key: str
    unit: str
    source_id: Any
    ingestion_run_id: Any
    valid_from: datetime
    value_type: ValueType = "numeric"

    def __post_init__(self) -> None:
        # The float coercion ``ObservationWrite`` gives the row path: a rounded
        # grid emits ``int`` counts beside ``0.0`` NoData cells, and psycopg
        # refuses a mixed list.
        self.value_numeric = [
            None if v is None else float(v) for v in self.value_numeric
        ]

    def __len__(self) -> int:
        return len(self.feature_idx)

    def to_writes(self, features: ColumnarFeatures) -> list[ObservationWrite]:
        return [
            ObservationWrite(
                feature_id=features.ids[int(self.feature_idx[i])],
                source_id=self.source_id,
                ingestion_run_id=self.ingestion_run_id,
                attribute_key=self.attribute_key,
                value_type=self.value_type,
                value_numeric=self.value_numeric[i],
                quality_flag=self.quality_flag[i],
                unit=self.unit,
                valid_from=self.valid_from,
                lineage_json=self.lineage_json[i],
            )
            for i in range(len(self.feature_idx))
        ]


@dataclass
class ColumnarRelationships:
    """``parent -> features[child_idx[i]]`` spatial-containment style edges.

    ``parent_ids`` holds ALREADY-PERSISTED upstream ids (the analysis region,
    the grid cells) — never same-batch provisional handles — so only the
    child side needs resolution against the applied feature ids.
    """

    parent_ids: list[Any]
    child_idx: np.ndarray

    relationship_kind: RelationshipKind
    derived_from_ingestion_run_id: Any
    valid_from: datetime

    def __len__(self) -> int:
        return len(self.parent_ids)

    def to_writes(self, features: ColumnarFeatures) -> list[RelationshipWrite]:
        return [
            RelationshipWrite(
                parent_feature_id=self.parent_ids[i],
                child_feature_id=features.ids[int(self.child_idx[i])],
                relationship_kind=self.relationship_kind,
                derived_from_ingestion_run_id=self.derived_from_ingestion_run_id,
                valid_from=self.valid_from,
            )
            for i in range(len(self.parent_ids))
        ]


@dataclass
class ColumnarCuratedBatch:
    """Columnar sibling of ``CuratedWriteBatch``; ``materialize()`` bridges."""

    features: ColumnarFeatures
    observations: ColumnarObservations | None = None
    relationships: ColumnarRelationships | None = None
    details_json: dict[str, Any] = field(default_factory=dict)
    materialize_applied_rows: bool = True
    """Return per-row storage objects after apply.

    Metro terminal layers such as ``sample_point`` are consumed from canonical
    DuckDB tables, not from ``LoaderRunResult.applied``.  They opt out to avoid
    rebuilding millions of Python objects immediately after bulk insertion.
    Upstream-producing columnar loaders keep the compatibility default.
    """
    preapplied_filter_identities: frozenset[FilterIdentity] = frozenset()
    """Exact, versioned filter policies already applied before row encoding."""
    required_artifacts: list[RequiredArtifact] = field(default_factory=list)

    @property
    def n_features(self) -> int:
        return len(self.features)

    @property
    def n_observations(self) -> int:
        return 0 if self.observations is None else len(self.observations)

    @property
    def n_relationships(self) -> int:
        return 0 if self.relationships is None else len(self.relationships)

    def materialize(self) -> CuratedWriteBatch:
        """The exact row batch the stage-1 emit produced (single source of
        truth for both forms — parity is by construction)."""
        return CuratedWriteBatch(
            features=self.features.to_writes(),
            observations=(
                []
                if self.observations is None
                else self.observations.to_writes(self.features)
            ),
            relationships=(
                []
                if self.relationships is None
                else self.relationships.to_writes(self.features)
            ),
            details_json=self.details_json,
            required_artifacts=self.required_artifacts,
        )


def batch_counts(
    batch: CuratedWriteBatch | ColumnarCuratedBatch,
) -> tuple[int, int, int, int]:
    """(features, observations, relationships, grid layers) for either batch form."""
    if isinstance(batch, ColumnarCuratedBatch):
        return batch.n_features, batch.n_observations, batch.n_relationships, 0
    return (
        len(batch.features),
        len(batch.observations),
        len(batch.relationships),
        len(batch.grid_layers),
    )


def apply_filters_columnar(
    batch: ColumnarCuratedBatch, filters: list[FeatureFilter]
) -> ColumnarCuratedBatch:
    """Columnar mirror of ``loaders.filters.apply_filters``: drop features any
    filter rejects, cascading their observations and relationships. Filter
    predicates read only ``attributes_json`` (the ``FeatureFilter`` contract),
    so a lightweight per-row shim carries the attrs dict to ``keep``."""
    if not filters:
        return batch

    class _AttrShim:
        __slots__ = ("attributes_json",)

        def __init__(self, attrs: dict[str, Any]) -> None:
            self.attributes_json = attrs

    f = batch.features
    keep = np.fromiter(
        (
            all(flt.keep(_AttrShim(attrs)) for flt in filters)  # type: ignore[arg-type]
            for attrs in f.attributes_json
        ),
        dtype=np.bool_,
        count=len(f),
    )
    if keep.all():
        return batch

    kept_idx = np.flatnonzero(keep)
    old_to_new = np.full(len(f), -1, dtype=np.int64)
    old_to_new[kept_idx] = np.arange(kept_idx.size)

    features = ColumnarFeatures(
        ids=[f.ids[i] for i in kept_idx],
        geometry_wkb=[f.geometry_wkb[int(i)] for i in kept_idx],
        source_record_ref=[f.source_record_ref[i] for i in kept_idx],
        attributes_json=[f.attributes_json[int(i)] for i in kept_idx],
        feature_type_id=f.feature_type_id,
        type_slug=f.type_slug,
        source_id=f.source_id,
        ingestion_run_id=f.ingestion_run_id,
        valid_from=f.valid_from,
        name=f.name,
    )

    observations = batch.observations
    if observations is not None:
        o_keep = keep[observations.feature_idx]
        observations = ColumnarObservations(
            feature_idx=old_to_new[observations.feature_idx[o_keep]],
            value_numeric=[
                v for v, k in zip(observations.value_numeric, o_keep, strict=True) if k
            ],
            quality_flag=[
                v for v, k in zip(observations.quality_flag, o_keep, strict=True) if k
            ],
            lineage_json=[
                v for v, k in zip(observations.lineage_json, o_keep, strict=True) if k
            ],
            attribute_key=observations.attribute_key,
            unit=observations.unit,
            source_id=observations.source_id,
            ingestion_run_id=observations.ingestion_run_id,
            valid_from=observations.valid_from,
            value_type=observations.value_type,
        )

    relationships = batch.relationships
    if relationships is not None:
        r_keep = keep[relationships.child_idx]
        relationships = ColumnarRelationships(
            parent_ids=[
                p for p, k in zip(relationships.parent_ids, r_keep, strict=True) if k
            ],
            child_idx=old_to_new[relationships.child_idx[r_keep]],
            relationship_kind=relationships.relationship_kind,
            derived_from_ingestion_run_id=relationships.derived_from_ingestion_run_id,
            valid_from=relationships.valid_from,
        )

    return ColumnarCuratedBatch(
        features=features,
        observations=observations,
        relationships=relationships,
        details_json=batch.details_json,
        materialize_applied_rows=batch.materialize_applied_rows,
        preapplied_filter_identities=batch.preapplied_filter_identities,
        required_artifacts=batch.required_artifacts,
    )


__all__ = [
    "ColumnarCuratedBatch",
    "ColumnarFeatures",
    "ColumnarObservations",
    "ColumnarRelationships",
    "apply_filters_columnar",
    "batch_counts",
]


@dataclass(slots=True)
class LiteRow:
    """Duck-typed applied row (feature/observation/relationship shapes share it;
    unused fields stay ``None``).

    Lives beside ``ColumnarCuratedBatch`` because it is what applying one
    RETURNS, and every storage adapter that applies a columnar batch has to
    build it. It was defined inside the DuckDB adapter until the Postgres one
    needed it too — an adapter is the wrong place for a shape both adapters
    produce.
    """

    id: Any
    feature_type_id: Any = None
    type_slug: str | None = None
    source_id: Any = None
    ingestion_run_id: Any = None
    geometry_wkb_hex: str | None = None
    name: str | None = None
    source_record_ref: str | None = None
    attributes_json: dict[str, Any] | None = None
    valid_from: Any = None
    valid_to: Any = None
    is_current: bool = True
    created_at: Any = None
    # observation extras
    feature_id: Any = None
    attribute_key: str | None = None
    value_numeric: float | None = None
    quality_flag: str | None = None
    unit: str | None = None
    # relationship extras
    parent_feature_id: Any = None
    child_feature_id: Any = None
    relationship_kind: str | None = None
    derived_from_ingestion_run_id: Any = None


def applied_feature_rows(
    features: ColumnarFeatures, applied_ids: list[str], now: datetime
) -> list[LiteRow]:
    """The shared compatibility shape; adapters own reconciliation and writes."""
    return [
        LiteRow(
            id=applied_ids[i],
            feature_type_id=features.feature_type_id,
            type_slug=features.type_slug,
            source_id=features.source_id,
            ingestion_run_id=features.ingestion_run_id,
            geometry_wkb_hex=features.geometry_wkb[i].hex().upper(),
            name=features.name,
            source_record_ref=features.source_record_ref[i],
            attributes_json=features.attributes_json[i],
            valid_from=features.valid_from,
            created_at=now,
        )
        for i in range(len(features))
    ]


def applied_observation_rows(
    observations: ColumnarObservations,
    feature_ids: list[str],
    new_ids: Sequence[str] | Mapping[int, str],
    kept: dict[int, tuple[str, Any, Any, Any]],
    now: datetime,
) -> list[LiteRow]:
    """Preserve stored temporal metadata on unchanged observations."""
    rows = []
    for i in range(len(observations)):
        stored = kept.get(i)
        rows.append(
            LiteRow(
                id=stored[0] if stored else new_ids[i],
                feature_id=feature_ids[i],
                source_id=observations.source_id,
                ingestion_run_id=stored[1] if stored else observations.ingestion_run_id,
                attribute_key=observations.attribute_key,
                value_numeric=observations.value_numeric[i],
                quality_flag=observations.quality_flag[i],
                unit=observations.unit,
                valid_from=stored[2] if stored else observations.valid_from,
                created_at=stored[3] if stored else now,
            )
        )
    return rows
