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


__all__ = [
    "ConfigSnapshotId",
    "DataSourceId",
    "FeatureId",
    "FeatureTypeId",
    "FileAssetId",
    "IndicatorResultSetId",
    "IngestionRunId",
    "ObservationId",
    "ProjectId",
    "QuarantineRowId",
    "RelationshipId",
    "ReportRunId",
    "RunId",
    "ScenarioDeltaId",
    "ScenarioId",
    "TaskId",
]
