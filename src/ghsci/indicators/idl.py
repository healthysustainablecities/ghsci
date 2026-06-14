"""Indicator IDL — Pydantic v2 single source of truth.

Per ``docs/architecture/08_INDICATOR_AUTHORING.md`` "Indicator IDL":
every typed surface (``Input`` discriminated union, parameters
schema, result row, context) is a Pydantic v2 model. The catalog's
JSON Schema columns are *generated* from these models;
hand-written JSON Schema is forbidden.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IndicatorResultSetId,
    ProjectId,
    ScenarioId,
    TaskId,
)
from ghsci.storage.interfaces.observation import QualityFlag, ValueType

# ---- Input discriminated union --------------------------------------


class _InputCommon(BaseModel):
    """Fields shared by every input kind."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    required: bool = True
    cardinality: Literal["one", "many"] = "many"
    filters: dict[str, Any] = {}
    grouped_by: str | None = None
    """Cross-grain aggregation hint (transitive containment only).
    Per ``08_INDICATOR_AUTHORING.md`` "Scope of grouped_by"; only
    meaningful on ``ObservationInput`` / ``IndicatorResultInput``."""


class FeatureInput(_InputCommon):
    """Kernel needs spatial objects of a given feature type."""

    input_kind: Literal["feature"] = "feature"
    feature_type_slug: str


class ObservationInput(_InputCommon):
    """Kernel needs measured/derived attribute values about features."""

    input_kind: Literal["observation"] = "observation"
    attribute_key: str
    feature_type_slug: str | None = None
    projection: Literal["values", "values_with_nulls"] | None = None
    """SQL-pushdown projection hint.

    ``"values"``: skip Pydantic row materialization; kernel receives
    ``dict[FeatureId, float]`` of only non-null observations.
    ``"values_with_nulls"``: same path but includes feature_ids whose
    observation is null; kernel receives ``dict[FeatureId, float | None]``.

    The second mode exists for Family 1 ``__legacy`` indicators that
    need column-level null detection (if EVERY observation for a city
    is null — e.g. no GTFS feed — emit ``score=None / quality_flag='null'``
    rather than 0). The modern Family 1 variants use ``"values"`` because
    soft-threshold scoring naturally lands at 0 for null distance.

    Skipping Pydantic row construction cut Family 1 modern wall-clock
    by ~70% (Slice 9 evidence); the same applies to legacy with the
    null-aware variant."""


class IndicatorResultInput(_InputCommon):
    """Kernel composes another indicator's results (composites)."""

    input_kind: Literal["indicator_result"] = "indicator_result"
    dependency_indicator_slug: str
    weight: float | None = None
    aggregation: Literal["mean", "weighted_mean"] | None = None
    """SQL-pushdown hint for grouped-aggregate indicators
    (Family 4 / 2-gc / 5).

    When set together with ``grouped_by``, the worker bypasses the
    full row materialization path and pushes the aggregation into a
    single DuckDB query. The kernel then receives ``inputs[alias]``
    as a ``dict[FeatureId, float]`` instead of the usual
    ``dict[FeatureId, list[IndicatorResultRow]]``.

    - ``"mean"``: arithmetic mean (Family 4 + 2-gc).
    - ``"weighted_mean"``: ``Σ(v·w) / Σw`` weighted mean (Family 5).
      Requires ``weight_input`` to point at the alias of a sibling
      ``ObservationInput`` whose ``attribute_key`` is the per-feature
      weight (e.g. ``population_total``)."""

    weight_input: str | None = None
    """When ``aggregation='weighted_mean'``, the alias of the sibling
    ``ObservationInput`` whose values are the per-feature weights.
    The worker reads its ``attribute_key`` + ``feature_type_slug``
    from ``spec.inputs[weight_input]`` and joins observation against
    indicator_result on ``feature_id`` in the pushdown query. The
    weight input itself is then NOT resolved separately — its
    contribution is captured by the upstream observation lineage in
    the indicator's fingerprint."""

    projection: Literal["values", "values_with_nulls"] | None = None
    """Per-feature values pushdown — skips Pydantic
    ``IndicatorResultRow`` materialisation.

    When set to ``"values"`` (and ``aggregation`` is None and
    ``grouped_by`` is None), the worker reads only
    ``(feature_id, value_numeric)`` from the upstream
    ``indicator_result_set`` and the kernel sees ``inputs[alias]``
    as a ``dict[FeatureId, float]`` instead of
    ``list[IndicatorResultRow]``. Non-finite values are filtered at
    the SQL level (NULL excluded; the kernel's old per-row
    isfinite() check still applies in Python for NaN / Inf safety).

    ``"values_with_nulls"``: same path but includes feature_ids whose
    upstream result is null; kernel receives ``dict[FeatureId, float | None]``.
    Mirrors ``ObservationInput`` — the Family 1 ``__legacy`` access scores
    need column-level null detection (an all-null upstream distance column,
    e.g. ``sp_distance_pt_stop_m`` in a no-GTFS project, must propagate as
    missing data, not 0).

    Same motivation as Slice 9 on ObservationInput: Family 3
    composites (``sp_daily_living_score``, ``sp_walkability_index``,
    ``sp_access_pt_any_score``) read 2-4 upstream indicator results
    and only need the per-feature scalar. The Pydantic
    materialisation costs ~35% of their wall-clock at medium scale
    (cProfile evidence: ~640 ms on a 1.85 s
    ``sp_daily_living_score`` profile)."""


class AssetInput(_InputCommon):
    """Kernel needs to read a registered file asset directly."""

    input_kind: Literal["asset"] = "asset"
    asset_role: str
    format: str | None = None


class ParameterInput(_InputCommon):
    """Parameter that is logically an input rather than a tuning knob."""

    input_kind: Literal["parameter"] = "parameter"
    parameter_key: str


# Discriminated union over ``input_kind``. Pydantic resolves the
# concrete subtype via the literal field tag.
InputBase = Annotated[
    FeatureInput
    | ObservationInput
    | IndicatorResultInput
    | AssetInput
    | ParameterInput,
    Field(discriminator="input_kind"),
]


# ---- IndicatorContext (passed to the kernel) ------------------------


class IndicatorContext(BaseModel):
    """Per ``10_INDICATOR_EXECUTION.md`` "Context shape".

    The kernel receives this; it does NOT receive repository ports or
    backend-specific objects. Anything durable goes through the
    worker.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    project_id: ProjectId
    task_id: TaskId
    result_set_id: IndicatorResultSetId
    indicator_slug: str
    code_version: str
    config_snapshot_id: ConfigSnapshotId
    scenario_id: ScenarioId | None = None
    network_mode: str | None = None
    """Travel-mode run dimension (walking / cycling / driving) — the configured
    street-network profile for this apply. Stamped on the result_set so
    walk/bike/car results coexist; kernels are mode-blind by contract."""
    work_dir: Path
    artifacts_dir: Path


# ---- Kernel-yielded result row --------------------------------------


class IndicatorResultRow(BaseModel):
    """Kernel-shape result row.

    Per ``10_INDICATOR_EXECUTION.md`` "Compute kernel contract": the
    kernel yields ``Iterable[IndicatorResultRow]``; the worker
    translates the single ``value`` into the correct
    ``value_numeric`` / ``value_text`` / ``value_json`` column on
    ``curated.indicator_result`` based on the indicator's declared
    ``value_type``.

    NB: this model is **distinct** from
    ``ghsci.storage.interfaces.indicator_result.IndicatorResultRow``,
    which carries the persisted shape (with the value-column-union
    invariant). They share a name across layers per the architecture
    docs but cross-layer imports are not legal.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_id: FeatureId
    value: float | int | bool | str | dict[str, Any] | list[Any] | None
    quality_flag: QualityFlag = "ok"
    confidence: float | None = None
    lineage_json: dict[str, Any] = {}

    @model_validator(mode="after")
    def _value_or_null_quality(self) -> IndicatorResultRow:
        """Quality flag ``null`` is the only path that allows
        ``value=None``. The worker enforces the value-column-union
        invariant when persisting; this guard catches the most
        common authoring bug at the IDL boundary."""
        if self.value is None and self.quality_flag != "null":
            raise ValueError(
                "value=None requires quality_flag='null' "
                "(the no-value sentinel); otherwise populate value"
            )
        return self


# Kernel-yielded result rows must be distinguishable from the
# storage-shape ``IndicatorResultRow``. Kernel code imports from
# ``ghsci.indicators``; storage code imports from
# ``ghsci.storage.interfaces.indicator_result``. Cross-layer mixing
# is rejected by code review (no test enforces it because the import
# graphs don't naturally intersect).


# ---- Helpers --------------------------------------------------------


_VALUE_TYPE_TO_PY: dict[ValueType, tuple[type, ...]] = {
    "numeric": (float, int),
    "integer": (int,),
    "boolean": (bool,),
    "text": (str,),
    "categorical": (str,),
    "object": (dict,),
    "array": (list,),
}


def value_type_python_types(value_type: ValueType) -> tuple[type, ...]:
    """Return the Python types accepted for a given declared
    ``value_type``. Used by sync-time IDL coherence checks."""
    return _VALUE_TYPE_TO_PY[value_type]


__all__ = [
    "AssetInput",
    "FeatureInput",
    "IndicatorContext",
    "IndicatorResultInput",
    "IndicatorResultRow",
    "InputBase",
    "ObservationInput",
    "ParameterInput",
    "value_type_python_types",
]
