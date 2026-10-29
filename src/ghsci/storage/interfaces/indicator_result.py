"""``IndicatorResultRepository`` — result_set + result rows + duplicate guard."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, model_validator

from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IndicatorResultGenerationId,
    IndicatorResultSetId,
    IngestionRunId,
    ScenarioId,
    TaskRunId,
)
from ghsci.storage.interfaces.observation import (
    QualityFlag,
    ValueType,
    check_one_value,
)

IndicatorRunStatus = Literal["running", "succeeded", "failed", "stale", "cancelled"]

EPHEMERAL_GRAIN_LINEAGE_KEY = "ephemeral_grain"
"""``lineage_json`` marker for a rowless-BY-DESIGN result set, valued with the
grain. Single source of truth — ``ghsci.indicators._ephemeral`` re-exports it,
and the retention prune stamps it, so the two can never drift."""


class IndicatorResultSetRow(BaseModel):
    """One row from ``curated.indicator_result_set``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: IndicatorResultSetId
    indicator_slug: str
    task_run_id: TaskRunId
    scenario_id: ScenarioId | None = None
    network_mode: str | None = None
    source_ingestion_run_id: IngestionRunId | None = None
    config_snapshot_id: ConfigSnapshotId
    parameters_hash: str
    parameters_json: dict[str, Any] = {}
    input_fingerprint: str
    code_version: str
    status: IndicatorRunStatus
    lineage_json: dict[str, Any] = {}
    created_at: datetime
    completed_at: datetime | None = None


class IndicatorResultGenerationRow(BaseModel):
    """One atomically published collection of indicator result sets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: IndicatorResultGenerationId
    scenario_id: ScenarioId | None = None
    network_mode: str | None = None
    config_snapshot_id: ConfigSnapshotId
    result_set_ids: dict[str, IndicatorResultSetId]
    published_at: datetime


class IndicatorResultRow(BaseModel):
    """One row from ``curated.indicator_result``.

    Carries the value-column-union invariant per
    ``06_CANONICAL_DATA_MODEL.md``: exactly one of
    ``value_numeric``/``value_text``/``value_json`` is populated unless
    ``quality_flag='null'``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    result_set_id: IndicatorResultSetId
    feature_id: FeatureId
    value_type: ValueType
    value_numeric: float | None = None
    value_text: str | None = None
    value_json: dict[str, Any] | list[Any] | None = None
    unit: str | None = None
    quality_flag: QualityFlag = "ok"
    confidence: float | None = None
    status: Literal["ok", "stale", "superseded"] = "ok"
    lineage_json: dict[str, Any] = {}
    computed_at: datetime

    @model_validator(mode="after")
    def _exactly_one_value(self) -> IndicatorResultRow:
        check_one_value(
            (self.value_numeric, self.value_text, self.value_json), self.quality_flag
        )
        return self


@dataclass(frozen=True)
class IndicatorResultBatch:
    """Validated columnar storage shape for one uniform result batch."""

    result_set_id: IndicatorResultSetId
    feature_ids: Sequence[Any]
    values: Any
    value_type: ValueType
    unit: str | None
    quality_flags: QualityFlag | Sequence[QualityFlag]
    confidence: float | None
    lineage_json: dict[str, Any]
    computed_at: datetime


@dataclass(frozen=True)
class ResultRetentionReport:
    """What ``prune_result_history`` deleted (or, on a dry run, would delete).

    ``superseded_*`` counts cover terminal result sets that no published
    generation references and that are not the newest succeeded set of their
    ``(indicator_slug, scenario_id, network_mode)`` key. ``ephemeral_*`` counts
    cover per-feature rows of compute-intermediate (non-portal-grain)
    indicators that pre-date the rowless-by-design change — their sets survive
    (provenance) and are stamped with the ephemeral lineage marker so a rowless
    set keeps reading as *by design*, never as *lost data*."""

    superseded_sets_deleted: int
    superseded_rows_deleted: int
    ephemeral_rows_deleted: int
    ephemeral_sets_stamped: int
    orphan_generations_deleted: int
    dry_run: bool


class IndicatorResultRepository(Protocol):
    """Result-set lifecycle + bulk write of result rows."""

    def validate_feature_ids(self, feature_ids: Iterable[FeatureId]) -> None:
        """Validate references without writing rows (compute intermediates).

        Uses the same existence rule as persisted results, in bounded chunks.
        Duplicate detection belongs to the intermediate dictionary builder.
        """

    def open_result_set(
        self,
        *,
        indicator_slug: str,
        task_run_id: TaskRunId,
        scenario_id: ScenarioId | None,
        config_snapshot_id: ConfigSnapshotId,
        parameters_hash: str,
        parameters_json: dict[str, Any],
        input_fingerprint: str,
        code_version: str,
        network_mode: str | None = None,
        source_ingestion_run_id: IngestionRunId | None = None,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        """Reserve a ``running`` result_set.

        Raises ``DuplicateRunError`` if a ``running`` or ``succeeded``
        row already exists for
        ``(indicator_slug, input_fingerprint, scenario_id, network_mode)``.
        ``network_mode`` is the travel-mode run dimension (mirrors
        ``scenario_id``) — walk/bike/car results coexist under it.
        """

    def write_indicator_results(
        self,
        result_set_id: IndicatorResultSetId,
        rows: Iterable[IndicatorResultRow],
    ) -> int:
        """Bulk-insert result rows under one result_set.

        Atomic with the result_set status update if the caller is
        inside a repository transaction; otherwise atomic per call.
        Returns the row count written.
        """

    def write_results_and_complete(
        self,
        result_set_id: IndicatorResultSetId,
        rows: Iterable[IndicatorResultRow],
        *,
        completed_at: datetime,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        """Atomically write result rows and transition the result_set to
        ``succeeded``.

        This is the worker's success path. Storage owns the transaction boundary
        so a completion failure cannot leave partially written rows attached to a
        failed result_set.
        """

    def write_batch_and_complete(
        self,
        result_set_id: IndicatorResultSetId,
        batch: IndicatorResultBatch,
        *,
        completed_at: datetime,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        """Atomically persist a columnar batch and complete its result set."""

    def complete_result_set(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        lineage_json: dict[str, Any] | None = None,
    ) -> IndicatorResultSetRow:
        """Atomic transition out of ``running``."""

    def publish_generation(
        self,
        *,
        generation_id: IndicatorResultGenerationId,
        scenario_id: ScenarioId | None,
        network_mode: str | None,
        config_snapshot_id: ConfigSnapshotId,
        result_set_ids: Sequence[IndicatorResultSetId],
        published_at: datetime,
    ) -> IndicatorResultGenerationRow:
        """Atomically replace the serving generation for one scenario/mode.

        Every member must be a succeeded result set with the requested
        scenario/mode and each indicator slug may appear at most once. A failed
        validation or transaction leaves the previous publication untouched.
        Repeating the exact generation is idempotent.
        """

    def get_result_set(
        self, result_set_id: IndicatorResultSetId
    ) -> IndicatorResultSetRow:
        """Single-row fetch. Raises ``NotFoundError``."""

    def find_active_result_set(
        self,
        *,
        indicator_slug: str,
        input_fingerprint: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        """Returns the active ``running``/``succeeded`` row, if any."""

    def find_current_succeeded_result_set(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        """The published result set for one indicator/scenario/mode."""

    def find_latest_succeeded_result_set(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorResultSetRow | None:
        """Newest succeeded set, including an unpublished build generation.

        Planner and in-run dependency resolution use this private-build view;
        API, tile and export surfaces must use the published current view.
        """

    def current_succeeded_sets_by_slug(
        self,
        *,
        network_mode: str,
        scenario_id: ScenarioId | None = None,
    ) -> dict[str, IndicatorResultSetRow]:
        """The *current* succeeded result set for every indicator slug, keyed by
        slug, for ``(network_mode, scenario_id)`` — the authoritative "which
        indicators are computed" read-model in **one** query (over the deduped
        ``serving.indicator_result_set_v``, which holds ≤1 current row per
        slug/scenario/mode). Replaces the per-slug
        ``find_current_succeeded_result_set`` loop in ``GET /indicators`` so the
        endpoint is cheap enough to poll live during a run; the frontend derives
        the computed count from the resulting per-item ``computed`` flags."""
        ...

    def reconcile_orphaned(self) -> int:
        """Flip every ``running`` indicator_result_set to ``failed``.

        Called when a project backend is opened, paired with global run/task
        reconciliation and ingestion_run reconciliation. This clears rows left
        behind by a killed worker before they can block duplicate-run guards or
        masquerade as reusable work.
        """

    def delete_all(self) -> int:
        """Delete every result set + its per-feature rows for this project.

        The data-only cleanup behind Settings → Maintenance "Delete indicator
        results": wipes computed results so they can be recomputed without a full
        re-ingest, leaving features/observations untouched. Returns the number of
        result *sets* removed. Idempotent (returns 0 when there are none)."""

    def prune_result_history(
        self,
        *,
        ephemeral_slugs_to_grain: Mapping[str, str],
        dry_run: bool = False,
    ) -> ResultRetentionReport:
        """Retention: keep only what serving and provenance actually read.

        Kept sets are exactly: members of any *published* generation (the
        serving pointer), the newest succeeded set per ``(indicator_slug,
        scenario_id, network_mode)`` (the planner's private-build reuse view),
        and every non-terminal (``running``) set. Every other set is deleted
        together with its per-feature rows, and generation manifests no
        publication references any more go with them.

        Additionally, per-feature rows of the given compute-intermediate slugs
        (``ephemeral_slugs_to_grain``: slug → its ``result_grain``) are purged
        from the *surviving* sets — the rowless-by-design change stopped
        writing them, this removes the historical ones — and each purged set's
        ``lineage_json`` gains the ephemeral marker (valued with the grain) so
        rowless keeps meaning *by design*, never *lost*.

        ``dry_run=True`` computes the same counts with SELECTs only and
        mutates nothing. Idempotent: a second run reports zeros."""

    def list_results(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[IndicatorResultRow]:
        """Paginated read of one result_set's rows."""

    def list_values_for_set(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        include_nulls: bool = False,
    ) -> dict[FeatureId, float | None]:
        """Projection pushdown — return only ``(feature_id, value_numeric)``.

        Skips Pydantic row materialization for Family-3 composite
        indicators that only need the per-feature scalar.

        ``include_nulls=False`` (default): rows with
        ``value_numeric IS NULL`` are omitted from the result.
        ``include_nulls=True``: NULL rows included with value ``None`` —
        the Family 1 access scores use this so an origin that can't reach its
        destination arrives as ``None`` and is scored 0 (counted in the grid
        mean) rather than dropped by the NULL filter.

        Mirrors ``ObservationRepository.list_current_values`` —
        cProfile evidence on ``sp_daily_living_score`` (medium scale,
        4 upstream Family-1 inputs × 29.4k rows each) showed
        ``IndicatorResultRow`` Pydantic construction at 35% of
        wall-clock.
        """

    def export_current_results_parquet(self, *, output_path: Path) -> None:
        """Stream every current baseline result to a long-format parquet file.

        Covers every indicator slug and EVERY network mode in one pass — the
        snapshot's results file is rebuilt wholesale, so exporting only the
        mode a run happened to compute would silently drop the other mode's
        results from the snapshot on every rebuild. Scenario results are
        excluded: a snapshot is a baseline artifact.

        Database-native and unpaginated, for the same reason as
        ``ObservationRepository.export_current_observations_parquet``.
        ``output_path`` must not already exist. Ordered by
        ``(indicator_slug, network_mode, feature_id)``.
        """

    def aggregate_by_parent(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        parent_type_slug: str,
        relationship_kind: str = "spatial_containment",
        agg: Literal["mean"] = "mean",
        scenario_id: ScenarioId | None = None,
    ) -> dict[FeatureId, float]:
        """SQL-pushdown aggregation: per-parent ``agg`` of one
        result_set's rows, joined through current
        ``feature_relationship`` of ``relationship_kind`` (default
        ``spatial_containment``) where the parent is of
        ``parent_type_slug``.

        Returns ``{parent_feature_id: scalar}`` skipping the row
        materialization the worker would otherwise pay (UUID
        construction, Pydantic validation, JSON parse for every
        upstream row). Profile-evidence-backed; see
        ``IndicatorResultInput.aggregation`` for the kernel-side
        wiring.

        v1 supports ``agg="mean"`` only (arithmetic, value_type ==
        "numeric", null/NaN-skipping). Weighted-mean lands in a
        sibling method (``aggregate_weighted_by_parent``).

        Each mean is ``math.fsum(values) / len(values)``: a correctly
        rounded sum depends on the values alone — never on storage order or
        parallelism — so repeated runs, and the two engines, agree bit for bit.
        """

    def aggregate_weighted_by_parent(
        self,
        result_set_id: IndicatorResultSetId,
        *,
        parent_type_slug: str,
        weight_attribute_key: str,
        weight_feature_type_slug: str,
        weight_multiplier_feature_attribute: str | None = None,
        keep_null_weights: bool = False,
        relationship_kind: str = "spatial_containment",
        scenario_id: ScenarioId | None = None,
    ) -> dict[FeatureId, float]:
        """SQL-pushdown weighted mean: per-parent
        ``SUM(value × weight × multiplier) / SUM(weight × multiplier)``.

        ``weight`` is the ``observation.value_numeric`` of ``weight_attribute_key`` on
        the child feature (population). ``multiplier``, when
        ``weight_multiplier_feature_attribute`` is given, is a numeric key of the
        child's ``attributes_json`` — ``analysis_region_overlap_fraction``, the share
        of the cell lying inside the unbuffered analysis region. Population is
        extensive, so a boundary cell contributes its people in proportion. Omitted,
        the mean is the plain ``SUM(v·w)/SUM(w)``.

        Population-weighted regional roll-ups (the ``pop_*`` family). Collapses what
        would be a Python dict-zip + per-region multiply-add loop into one SQL
        weighted aggregate.

        A child participates when it has a containment edge and a finite indicator
        value; a null/non-finite value excludes it from numerator *and* denominator.
        A participating child with a missing, non-finite or negative weight — or a
        missing/out-of-[0,1] multiplier — **raises** (``PreconditionFailedError``).
        Missing population is not zero population: dropping such a child would
        understate the region silently, so it must be an error rather than a filter.
        A group whose effective denominator is zero yields no row. Both sums run
        in ascending child ``feature_id`` order, so repeated runs agree bit for bit.

        ``keep_null_weights`` is legacy GHSCI's denominator: a child whose value is
        null or non-finite still counts in ``SUM(weight × multiplier)``, and is
        validated like any other child, but contributes nothing to the numerator
        (``(pop_est * value).sum() / pop_est.sum()``). A group with no valued child
        yields no row, as legacy's all-NaN column gives NaN.

        The rules are stated once in ``ghsci.indicators._weights``; this pushdown and
        the scenario-path Python aggregation must both obey them.

        v1 scope: ``scenario_id is None`` only — under an overlay the caller runs the
        Python path instead.
        """


__all__ = [
    "EPHEMERAL_GRAIN_LINEAGE_KEY",
    "IndicatorResultBatch",
    "IndicatorResultRepository",
    "IndicatorResultRow",
    "IndicatorResultSetRow",
    "IndicatorRunStatus",
    "ResultRetentionReport",
]
