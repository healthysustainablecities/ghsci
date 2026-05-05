"""``curated.feature`` writes + scenario-aware reads.

Per ``docs/architecture/06_CANONICAL_DATA_MODEL.md`` ``curated.feature``.
This is per-project canonical state — the backend handle is itself
project-scoped (see ``StorageManager.open_project_backend``), so no
``project_id`` parameter appears on individual methods.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ScenarioId,
)


class FeatureRow(BaseModel):
    """One row from ``curated.feature``.

    ``geometry`` is carried as a WKB hex string in the row model so the
    repository surface stays Pydantic-friendly across backends. The
    DuckDB adapter (M4) handles encode/decode.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: FeatureId
    feature_type_id: FeatureTypeId
    type_slug: str
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    geometry_wkb_hex: str
    name: str | None = None
    source_record_ref: str
    attributes_json: dict[str, Any] = {}
    valid_from: datetime
    valid_to: datetime | None = None
    is_current: bool
    created_at: datetime


class FeatureWrite(BaseModel):
    """Input shape for ``bulk_insert_features``.

    ``id`` is optional: when ``None`` the repository generates one;
    when caller-provided, the repository uses it verbatim. Pre-
    allocating ids client-side is the supported pattern when a
    loader needs to reference its own features in the same
    ``CuratedWriteBatch`` (e.g. ``GridLoader`` emitting cells +
    spatial_containment relationships in one atomic apply).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: FeatureId | None = None
    feature_type_id: FeatureTypeId
    type_slug: str
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    geometry_wkb_hex: str
    name: str | None = None
    source_record_ref: str
    attributes_json: dict[str, Any] = {}
    valid_from: datetime


class FeatureRepository(Protocol):
    """Atomic write + scenario-aware read surface for ``curated.feature``."""

    def bulk_insert_features(
        self,
        features: Iterable[FeatureWrite],
    ) -> list[FeatureRow]:
        """Insert + retire-current in one transaction.

        Enforces the partial-unique invariant on
        ``(feature_type_id, source_id, source_record_ref)`` where
        ``is_current = true``. Direct UPDATEs to ``is_current`` are
        forbidden — this method is the only legal write path.
        """

    def get(
        self,
        feature_id: FeatureId,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> FeatureRow:
        """Single-row scenario-aware fetch. Raises ``NotFoundError``."""

    def list_current_features(
        self,
        *,
        feature_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[FeatureRow]:
        """Scenario-aware paginated read of current features.

        When ``scenario_id`` is non-null, the repository resolves the
        ancestor chain via ``ScenarioRepository.resolve_ancestor_chain``
        and applies delta operations (adds union with baseline, removes
        filter out, overrides supersede). Application code never
        composes overlays manually.
        """


__all__ = ["FeatureRepository", "FeatureRow", "FeatureWrite"]
