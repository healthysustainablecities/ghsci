"""Columnar curated-write batches — plan P5 (decision D3, stage 2).

The metro-scale raster-grid strategies and sample-point street walk emit
millions of rows whose only production
consumer is the storage layer's Arrow bulk insert. Building three pydantic
models per row just to read their attributes back out is ~70 % of stage-1
emit cost and the dominant RSS term. This module is the columnar contract
between those loaders and the runner/storage:

- ``ColumnarFeatures`` / ``ColumnarRelationships`` hold per-row values as
  parallel lists/arrays, with batch-uniform values (feature type, source, run id,
  timestamps…) stored ONCE as scalars. The values of the squares are layers
  (``GridLayerWrite``), so this form has no observations.
- ``ColumnarCuratedBatch`` is what a loader's ``derive_columnar`` returns.
  ``materialize()`` produces the exact ``CuratedWriteBatch`` the stage-1
  row emit produced — same objects field-for-field — so ``derive()`` keeps
  its historical row contract for tests and direct callers, and parity
  between the two forms is definitional, not re-implemented.
- A columnar loader applies its own filters while it builds the columns; the
  runner's Filter phase is for rows.

Scope note: this is deliberately NOT a general replacement for
``CuratedWriteBatch`` — only uniform single-feature-type batches use it,
which is precisely the metro-scale shape. Everything else keeps rows.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import numpy as np

from ghsci.loaders.types import CuratedWriteBatch
from ghsci.spatial.lattice import Lattice
from ghsci.storage.grid_layers import GridLayerWrite
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipWrite,
)
from ghsci.storage.interfaces.loader_manifest import RequiredArtifact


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
    relationships: ColumnarRelationships | None = None
    lattice: Lattice | None = None
    """What the ``row`` and ``col`` of the squares count in."""
    grid_layers: list[GridLayerWrite] = field(default_factory=list)
    """The values on the squares, by the ids of ``features`` (ADR 0028)."""
    details_json: dict[str, Any] = field(default_factory=dict)
    materialize_applied_rows: bool = True
    """Return per-row storage objects after apply.

    Metro terminal layers such as ``sample_point`` are consumed from canonical
    DuckDB tables, not from ``LoaderRunResult.applied``.  They opt out to avoid
    rebuilding millions of Python objects immediately after bulk insertion.
    Upstream-producing columnar loaders keep the compatibility default.
    """
    required_artifacts: list[RequiredArtifact] = field(default_factory=list)

    @property
    def n_features(self) -> int:
        return len(self.features)

    @property
    def n_relationships(self) -> int:
        return 0 if self.relationships is None else len(self.relationships)

    def materialize(self) -> CuratedWriteBatch:
        """The exact row batch the stage-1 emit produced (single source of
        truth for both forms — parity is by construction)."""
        return CuratedWriteBatch(
            features=self.features.to_writes(),
            relationships=(
                []
                if self.relationships is None
                else self.relationships.to_writes(self.features)
            ),
            lattice=self.lattice,
            grid_layers=self.grid_layers,
            details_json=self.details_json,
            required_artifacts=self.required_artifacts,
        )


def batch_counts(
    batch: CuratedWriteBatch | ColumnarCuratedBatch,
) -> tuple[int, int, int, int]:
    """(features, observations, relationships, grid layers) for either batch form."""
    if isinstance(batch, ColumnarCuratedBatch):
        n_layers = len(batch.grid_layers)
        return batch.n_features, 0, batch.n_relationships, n_layers
    return (
        len(batch.features),
        len(batch.observations),
        len(batch.relationships),
        len(batch.grid_layers),
    )


__all__ = [
    "ColumnarCuratedBatch",
    "ColumnarFeatures",
    "ColumnarRelationships",
    "batch_counts",
]


@dataclass(slots=True)
class LiteRow:
    """Duck-typed applied row (the feature and relationship shapes share it;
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
    # relationship extras
    parent_feature_id: Any = None
    child_feature_id: Any = None
    relationship_kind: str | None = None
    derived_from_ingestion_run_id: Any = None


def applied_feature_rows(
    features: ColumnarFeatures, applied_ids: list[str], now: datetime
) -> list[LiteRow]:
    """The shared compatibility shape; adapters own reconciliation and writes. The
    ids are UUIDs, as those of rows read back."""
    return [
        LiteRow(
            id=UUID(applied_ids[i]),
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
