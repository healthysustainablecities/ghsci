"""``curated.observation`` — long-format measured/derived values per feature."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

from pydantic import BaseModel, ConfigDict, model_validator

from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    IngestionRunId,
    ObservationId,
    ScenarioId,
)

# Closed v1 vocabulary, mirrored across the codebase from
# ghsci.catalog.enums.VALUE_TYPES (kept in sync via test).
ValueType = Literal[
    "numeric", "integer", "boolean", "text", "categorical", "object", "array"
]

QualityFlag = Literal[
    "null", "ok", "low_coverage", "imputed", "interpolated", "suspect"
]


class ObservationLineage(NamedTuple):
    """Just the two fields the indicator fingerprint hashes off an observation.

    Field names match ``ObservationRow`` so this structurally satisfies the
    fingerprint's ``HasLineage`` Protocol — same hash, without validating the
    columns it never reads.
    """

    id: ObservationId
    ingestion_run_id: IngestionRunId


class ObservationRow(BaseModel):
    """One row from ``curated.observation``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: ObservationId
    feature_id: FeatureId
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    attribute_key: str
    value_type: ValueType
    value_numeric: float | None = None
    value_text: str | None = None
    value_json: dict[str, Any] | list[Any] | None = None
    unit: str | None = None
    quality_flag: QualityFlag = "ok"
    confidence: float | None = None
    lineage_json: dict[str, Any] = {}
    valid_from: datetime
    valid_to: datetime | None = None
    is_current: bool
    created_at: datetime

    @model_validator(mode="after")
    def _exactly_one_value(self) -> ObservationRow:
        populated = [
            v
            for v in (self.value_numeric, self.value_text, self.value_json)
            if v is not None
        ]
        # quality_flag='null' encodes "no value" so empty is allowed only
        # when the row is explicitly flagged.
        if self.quality_flag == "null":
            return self
        if len(populated) != 1:
            raise ValueError(
                "exactly one of value_numeric / value_text / value_json must "
                "be populated (quality_flag='null' encodes the no-value case)"
            )
        return self


class ObservationWrite(BaseModel):
    """Input shape for ``bulk_upsert_current_observations``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_id: FeatureId
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    attribute_key: str
    value_type: ValueType
    value_numeric: float | None = None
    value_text: str | None = None
    value_json: dict[str, Any] | list[Any] | None = None
    unit: str | None = None
    quality_flag: QualityFlag = "ok"
    confidence: float | None = None
    lineage_json: dict[str, Any] = {}
    valid_from: datetime


class ObservationRepository(Protocol):
    """Long-format repository for ``curated.observation``."""

    def bulk_upsert_current_observations(
        self,
        observations: Iterable[ObservationWrite],
    ) -> list[ObservationRow]:
        """Retire-old + insert-new atomically per ``(feature_id, attribute_key)``.

        The only legal path to flip ``is_current``. Direct UPDATEs are
        forbidden; the contract tier (parameterized over every registered
        backend) enforces the invariant.
        """

    def retire_current_for_retired_features(self) -> int:
        """Retire current observations whose feature is no longer current;
        returns the number retired (0 == the zero-orphan invariant holds).
        The columnar apply retires its own batch's dependents scoped, so this
        full sweep is the audit path (startup reconcile, row-path hygiene,
        contract tests) — it retires rows whose feature was retired in the same
        curated write batch — the apply write path (``apply_curated_write_batch``)
        calls this between the feature write and the observation write so orphaned
        observations don't outlive their feature. Idempotent."""
        ...

    def exists_current_observation(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
    ) -> bool:
        """Whether a current observation exists for the feature type/key.

        This is a scalar planning/readiness probe. Implementations must not
        materialize ``ObservationRow`` objects to answer it.
        """

    def list_current_observation_lineage(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
    ) -> list[ObservationLineage]:
        """``list_current_observations`` narrowed to the two fingerprint fields.

        Same currency predicate and therefore the same row set — only the
        projection differs. Baseline only (no ``scenario_id``): the sole caller
        is the weighted-mean pushdown, itself gated on the baseline path.
        """

    def list_current_observations(
        self,
        *,
        attribute_key: str | None = None,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ObservationRow]:
        """Paginated, scenario-aware read of current observations.

        ``feature_type_slug`` is required (per
        ``03_STORAGE_ABSTRACTION.md``) so the partial-unique current-row
        index can be used for fast lookup. ``attribute_key=None`` returns every
        current observation of the type — what a loader-result rehydrate needs,
        since the manifest records produced types but not attribute keys. That
        form is baseline-only: a scenario overlay is defined per attribute, so
        combining it with ``scenario_id`` is an error.
        """

    def list_current_values(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        include_nulls: bool = False,
    ) -> dict[FeatureId, float | None]:
        """Projection pushdown — return only ``(feature_id, value_numeric)``.

        Skips Pydantic row materialization for indicators that only
        need scalar values (e.g. Family 1 soft-threshold access scores).

        ``include_nulls=False`` (default): observations with
        ``value_numeric IS NULL`` are omitted from the result.
        ``include_nulls=True``: NULL observations included with value
        ``None`` — the Family 1 access scores use this so an origin with no
        reachable destination arrives as ``None`` and is scored 0 (rather than
        dropped).
        """

    def list_for_feature(
        self,
        feature_id: FeatureId,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> list[ObservationRow]:
        """All current observations attached to one feature."""

    def digest_current_observations(
        self, *, attribute_key: str, feature_type_slug: str
    ) -> str:
        """Order-independent identity of the current rows' lineage pairs.

        Declared on the port for the same reason as
        ``FeatureRepository.digest_current_features``: it is the value-level
        agreement surface between backends.
        """
        ...

    def digest_current_values(
        self,
        *,
        attribute_key: str,
        feature_type_slug: str,
        include_nulls: bool = False,
    ) -> str:
        """Identity of the projected ``(feature_id, value_numeric)`` items."""
        ...

    def export_current_observations_parquet(self, *, output_path: Path) -> None:
        """Stream every current observation to a long-format parquet file.

        The analytics-lane counterpart to the layer exports, and long rather
        than pivoted because the shape is genuinely long: attribute keys are
        open-ended, so a wide file would need a column per key discovered at
        write time and would change shape between generations.

        Database-native and unpaginated by design. The paginated reads next to
        this one exist to bound an API response; an export has no reader
        waiting on it, and going through them would mean one query per
        (attribute_key, feature_type) pair plus Python row materialisation for
        millions of rows. ``output_path`` must not already exist.

        Ordered by ``(attribute_key, feature_id)``: a re-export of unchanged
        data is byte-identical, and the file merges against an id-sorted layer
        export without a sort.
        """


__all__ = [
    "ObservationRepository",
    "ObservationRow",
    "ObservationWrite",
    "QualityFlag",
    "ValueType",
]
