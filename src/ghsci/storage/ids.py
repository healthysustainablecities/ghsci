"""Typed identifier aliases.

Stay as ``NewType`` so the static checker catches accidental mixing
(e.g. passing a ``FeatureId`` where a ``ScenarioId`` is expected) while
the runtime values remain plain ``UUID`` objects.
"""

from __future__ import annotations

from typing import NewType
from uuid import UUID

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
