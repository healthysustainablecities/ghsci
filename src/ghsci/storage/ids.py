"""Typed identifier aliases.

Stay as ``NewType`` so the static checker catches accidental mixing
(e.g. passing a ``FeatureId`` where a ``ScenarioId`` is expected) while
the runtime values remain plain ``UUID`` objects.
"""

from __future__ import annotations

from typing import NewType
from uuid import UUID

from uuid6 import uuid7

ProjectId = NewType("ProjectId", UUID)
ConfigSnapshotId = NewType("ConfigSnapshotId", UUID)
RunId = NewType("RunId", UUID)
TaskId = NewType("TaskId", UUID)

# The workflow model's execution levels (ADR 0003). Distinct NewTypes from
# RunId/TaskId on purpose: the project tier now references a *phase run* and a
# *task run*, and a checker that treated them as interchangeable with the old
# ids would not catch a call site left pointing at the retired model.
PhaseRunId = NewType("PhaseRunId", UUID)
TaskRunId = NewType("TaskRunId", UUID)

DataSourceId = NewType("DataSourceId", UUID)
IngestionRunId = NewType("IngestionRunId", UUID)
FileAssetId = NewType("FileAssetId", UUID)
QuarantineRowId = NewType("QuarantineRowId", UUID)

FeatureTypeId = NewType("FeatureTypeId", UUID)
FeatureId = NewType("FeatureId", UUID)
ObservationId = NewType("ObservationId", UUID)
RelationshipId = NewType("RelationshipId", UUID)

ScenarioId = NewType("ScenarioId", UUID)
ScenarioDeltaId = NewType("ScenarioDeltaId", UUID)

IndicatorResultSetId = NewType("IndicatorResultSetId", UUID)
IndicatorResultGenerationId = NewType("IndicatorResultGenerationId", UUID)
ReportRunId = NewType("ReportRunId", UUID)

# Identity tier (21_MULTI_USER.md). AuthSessionId is deliberately NOT here:
# a session is keyed by the SHA-256 of its random value — a str, never a UUID,
# and never held as the raw value outside the cookie.
AuthUserId = NewType("AuthUserId", UUID)
AuthInviteId = NewType("AuthInviteId", UUID)


__all__ = [
    "ConfigSnapshotId",
    "DataSourceId",
    "FeatureId",
    "FeatureTypeId",
    "FileAssetId",
    "IndicatorResultGenerationId",
    "IndicatorResultSetId",
    "IngestionRunId",
    "PhaseRunId",
    "ObservationId",
    "ProjectId",
    "QuarantineRowId",
    "RelationshipId",
    "ReportRunId",
    "TaskRunId",
    "RunId",
    "ScenarioDeltaId",
    "ScenarioId",
    "TaskId",
]


def new_row_id() -> UUID:
    """A fresh id for a row that has no natural or content-derived identity.

    UUIDv7, not v4: the leading 48 bits are a millisecond timestamp, so ids
    generated in sequence sort in creation order. The single audit point for the
    random-surrogate scheme, in the way ``loaders.builtins._feature_ids`` is the
    audit point for the deterministic uuid5 one.

    **Why the ids are generated here at all**, rather than by the database — this
    is the part worth not re-litigating, because Postgres 18 has a native
    ``uuidv7()`` and server-side generation would otherwise be the better default:

    - ``tasks.id`` is ``uuid5`` and must stay so. ``orchestration.dag`` derives it
      from ``(run_id, node_ref)`` precisely so a restarted run replans onto the
      same durable task identities instead of forking a parallel DAG. A
      server-generated id cannot be content-derived.
    - The same builder fills ``depends_on_task_ids`` with its siblings' ids before
      anything is inserted, so the ids have to exist ahead of the write.
    - DuckDB has no ``uuidv7()``. Generating server-side on Postgres would fork
      the two editions' write paths — ``INSERT ... RETURNING`` on one,
      pre-generation on the other — which is the divergence ADR 0007's shared
      ports exist to prevent.

    **The performance case is expected, not measured, and it is not automatic.**
    Time-ordered keys insert at the right-hand edge of a B-tree instead of at
    random leaves, which is what avoids page splits, index bloat and the
    write-amplification that full-page writes turn a split into. That is a real
    effect on Postgres, but its size here depends on facts nobody has measured
    yet: the tables that would show it are the bulk-insert ones in the project
    tier (``observation``, ``feature_relationship``, ``indicator_result``), and
    that tier has no Postgres adapter to benchmark against. On the global tier —
    a handful of rows per project — the whole index fits in cache and the
    difference should be nil. Treat any number claimed for this without a
    benchmark as unsupported. It is adopted now because it is free at the point
    of writing an id and expensive to retrofit across written rows, not because a
    speed-up has been demonstrated.

    **What deliberately does NOT use this:**

    - Content-addressed ids (``uuid5``): feature ids, task ids. Their value is
      that the same input yields the same id; ordering is not on offer.
    - Values that are never stored as a key — lock-owner tokens, request ids,
      temporary file and directory names. v4's full randomness is the point of a
      lock token, and a v7 there would leak the acquisition time for nothing.
    """
    return uuid7()
