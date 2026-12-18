"""Indicator IDL — Pydantic v2 single source of truth.

Per ``docs/architecture/08_INDICATOR_AUTHORING.md`` "Indicator IDL":
every typed surface (``Input`` discriminated union, parameters
schema, result row, context) is a Pydantic v2 model. The catalog's
JSON Schema columns are *generated* from these models;
hand-written JSON Schema is forbidden.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators.methodology import (
    DEFAULT_METHODOLOGY,
    MethodologyPolicy,
    resolve_methodology,
)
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

_QUALITY_FLAG: TypeAdapter[QualityFlag] = TypeAdapter(QualityFlag)
_CONFIDENCE: TypeAdapter[float | None] = TypeAdapter(float | None)


class _InputCommon(BaseModel):
    """Fields shared by every input kind."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    required: bool = True
    cardinality: Literal["one", "many"] = "many"
    filters: dict[str, Any] = {}
    grouped_by: str | None = None
    """Cross-grain aggregation hint (direct containment only).
    Per ``08_INDICATOR_AUTHORING.md`` "Scope of grouped_by".

    Meaningful on ``ObservationInput``, ``IndicatorResultInput`` and
    ``FeatureAttributeInput``. On the last of these it is what lets a kernel iterate the
    **containment set** rather than the rows it happens to have received: the grouping
    is driven by the edges, so every contained child is present, and one whose value is
    missing arrives as ``None`` instead of vanishing. A kernel that cannot see the
    difference between "not in the region" and "in the region but its data is gone" will
    silently under-count."""


class FeatureInput(_InputCommon):
    """Kernel needs spatial objects of a given feature type."""

    input_kind: Literal["feature"] = "feature"
    feature_type_slug: str
    projection: Literal["ids", "spatial", "points"] | None = None
    """Optional narrow projection for kernels that need identity only.

    ``"ids"`` resolves directly to a tuple of ``FeatureId`` values without
    selecting geometry, JSON attributes, or constructing ``FeatureRow`` models.
    ``"spatial"`` keeps only identity, type, geometry, and attributes in a
    compact tuple instead of a full SCD/source-lineage Pydantic model.
    ``"points"`` resolves point features to ``PointFeatures`` columns: the
    coordinates and the ``attribute_keys`` values, without WKB or JSON rows.
    """
    attribute_keys: tuple[str, ...] = ()
    """Attributes a ``"points"`` projection carries, as JSON value text."""
    aggregation: Literal["count", "parent"] | None = None
    """Database-side aggregation for direct containment groups; both require
    ``grouped_by``.

    ``"count"`` resolves to ``dict[parent_feature_id, int]``: for kernels that need
    only the number of children, avoiding a full child-row and relationship
    materialisation. ``"parent"`` resolves to ``dict[child_feature_id,
    parent_feature_id]``, each child's stored containment edge (the lowest parent
    if it has several; a child without one is absent): for kernels that group
    children they read in another projection.
    """

    @model_validator(mode="after")
    def _validate_feature_pushdown(self) -> FeatureInput:
        if self.projection is not None and self.aggregation is not None:
            raise ValueError(
                "FeatureInput projection and aggregation are mutually exclusive"
            )
        if self.projection is not None and self.grouped_by is not None:
            raise ValueError(
                "FeatureInput projection cannot be combined with grouped_by"
            )
        if self.aggregation is not None and self.grouped_by is None:
            raise ValueError("FeatureInput aggregation requires grouped_by")
        if self.attribute_keys and self.projection != "points":
            raise ValueError('FeatureInput attribute_keys requires projection="points"')
        return self


class FeatureAttributeInput(_InputCommon):
    """Kernel needs one scalar attribute off a feature type — no geometry, no rows.

    ``curated.feature.attributes_json`` holds per-feature scalars the loader derived
    while it had the geometry in hand (``area_km2``,
    ``analysis_region_overlap_fraction``). A kernel that only needs one of them should
    not have to pull whole ``FeatureRow``s — dragging a city's worth of WKB polygons
    through Pydantic to read one float per cell.

    Resolves to ``dict[FeatureId, float | None]``. ``None`` means the attribute is
    *absent*, which is kept distinct from ``0.0``: a missing coverage fraction is an
    error, a zero one is a legitimate weight of nothing.

    Declared as a first-class input (rather than read behind the kernel's back) so it
    lands in the catalog, the planner's feasibility pass, and the fingerprint like any
    other dependency — changing an overlap fraction has to invalidate the results that
    were weighted by it."""

    input_kind: Literal["feature_attribute"] = "feature_attribute"
    feature_type_slug: str
    attribute_key: str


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

    The Family 1 access scores use ``"values_with_nulls"`` so an origin that
    exists but can't reach the destination arrives as ``None`` and is scored 0
    (the "unify on 0" rule), counted in the grid mean — rather than being dropped
    by the NULL filter and silently excluded.

    Skipping Pydantic row construction cut Family 1 wall-clock by ~70%
    (Slice 9 evidence); the null-aware variant keeps that win."""

    @model_validator(mode="after")
    def _projection_excludes_grouped_by(self) -> ObservationInput:
        if self.projection is not None and self.grouped_by is not None:
            raise ValueError(
                "projection and grouped_by are mutually exclusive: "
                "projection is a per-feature scalar pushdown, grouped_by walks "
                "the containment tree to aggregate. Set at most one."
            )
        return self


class IndicatorResultInput(_InputCommon):
    """Kernel composes another indicator's results (composites)."""

    input_kind: Literal["indicator_result"] = "indicator_result"
    dependency_indicator_slug: str
    weight: float | None = None
    aggregation: Literal["mean", "weighted_mean"] | None = None
    """Hint for grouped-aggregate indicators (Family 4 / 2-gc / 5).

    When set together with ``grouped_by``, the worker aggregates
    without materializing the rows: a mean in one SQL query, a
    weighted mean in one Python kernel. The kernel then receives ``inputs[alias]``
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
    The worker reads its values with the mean, so the weight input
    itself is NOT resolved separately — its contribution is the digest
    of its values in the indicator's fingerprint."""

    weight_multiplier_input: str | None = None
    """Optional alias of a sibling ``FeatureAttributeInput`` whose per-feature scalar
    multiplies ``weight_input``, giving the *effective* weight::

        effective_weight = weight_value x multiplier_attribute

    This is how boundary coverage enters a regional aggregate. Population is
    extensive, so a grid cell only half inside the analysis region should bring half
    its people to the city's population-weighted mean — the multiplier is that cell's
    ``analysis_region_overlap_fraction``, and the resulting weighted mean is
    ``Σ(v·w·m) / Σ(w·m)``.

    Deliberately *not* a coverage-adjusted population stored at
    ingest: such a value goes stale the moment a scenario overrides ``population_total``
    or swaps a cell, and would quietly oblige scenario authors to maintain a second
    derived value by hand. Resolving both factors live means every scenario
    delta flows through for free.

    Both factors are validated per participating child: a missing, non-finite,
    negative or greater-than-one multiplier raises rather than degrading the mean.
    Like ``weight_input``, the alias is consumed by the aggregation and is not
    delivered to the kernel — but its resolved values ARE folded into the
    fingerprint, so changing only an overlap fraction still invalidates the result."""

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
    Mirrors ``ObservationInput`` — the Family 1 access scores use it so an origin
    that can't reach its destination arrives as ``None`` and is scored 0 (counted
    in the grid mean) rather than dropped by the NULL filter.

    Same motivation as Slice 9 on ObservationInput: Family 3
    composites (``sp_daily_living_score``, ``sp_walkability_index``,
    ``sp_access_pt_any_score``) read 2-4 upstream indicator results
    and only need the per-feature scalar. The Pydantic
    materialisation costs ~35% of their wall-clock at medium scale
    (cProfile evidence: ~640 ms on a 1.85 s
    ``sp_daily_living_score`` profile)."""

    @model_validator(mode="after")
    def _projection_excludes_grouped_by_and_aggregation(self) -> IndicatorResultInput:
        # The values pushdown only applies when neither grouping nor aggregation
        # is requested (per the projection docstring); combining them silently
        # drops the projection in the worker, so reject it at authoring time.
        if self.projection is not None and (
            self.grouped_by is not None or self.aggregation is not None
        ):
            raise ValueError(
                "projection is mutually exclusive with grouped_by/aggregation: "
                "projection is a per-feature scalar pushdown, grouped_by/"
                "aggregation roll child rows up to a parent grain. Set at most one."
            )
        return self

    @model_validator(mode="after")
    def _multiplier_requires_a_weight(self) -> IndicatorResultInput:
        # A multiplier scales a weight, so there must be a weight to scale. Whether
        # the named alias exists, is a FeatureAttributeInput, doesn't point back at
        # this input, and agrees on feature type are cross-input questions — the
        # decorator checks those, since only it sees the whole `inputs` mapping.
        if self.weight_multiplier_input is None:
            return self
        if self.aggregation != "weighted_mean" or self.weight_input is None:
            raise ValueError(
                "weight_multiplier_input requires aggregation='weighted_mean' and a "
                "weight_input: it multiplies the weight observation, so on its own it "
                "has nothing to multiply."
            )
        return self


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
    | FeatureAttributeInput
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
    shared_artifacts: SkipJsonSchema[RunScopedArtifactCache | None] = Field(
        default=None,
        exclude=True,
    )
    """Immutable derived artifacts shared by sibling kernels in this phase.

    This is an execution primitive, not a repository port. Direct kernel unit
    calls may leave it ``None``.
    """
    methodology: SkipJsonSchema[MethodologyPolicy] = Field(
        default_factory=lambda: resolve_methodology(DEFAULT_METHODOLOGY),
        exclude=True,
    )
    """Resolved science-methodology switches for this run (frozen policy, see
    ``ghsci.indicators.methodology``). Kernels branch on the per-behavior
    fields, never on the version string. Defaults to ``legacy_v0`` so direct
    kernel unit calls reproduce the frozen baseline."""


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

    @field_validator("value", mode="before")
    @classmethod
    def _preserve_scalar_types(cls, value: Any) -> Any:
        # Pydantic otherwise coerces numpy bools to 0.0/1.0 before the worker
        # can enforce a numeric indicator's no-booleans contract.
        import numpy as np

        if isinstance(
            value, complex | np.complexfloating | np.datetime64 | np.timedelta64
        ):
            raise ValueError(
                "indicator values must not coerce complex numbers or dates to numeric values"
            )
        return bool(value) if isinstance(value, np.bool_) else value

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


@dataclass(frozen=True)
class IndicatorResultBatch:
    """Columnar kernel output for high-cardinality, uniform-quality results.

    This execution transport avoids constructing one Pydantic object per
    feature. The worker still applies the indicator's value-type and range
    contract, and storage validates feature integrity atomically. Rows with
    heterogeneous quality/lineage remain on ``IndicatorResultRow``; kernels
    may split those into separate future batches rather than weakening this
    fast path's simple invariant.

    ``nulls`` marks features without a value: each stands for the row
    ``value=None, quality_flag="null"`` with ``null_lineage_json``, and its
    entry in ``values`` is ignored.
    """

    feature_ids: Sequence[Any]
    values: Sequence[Any]
    quality_flag: QualityFlag = "ok"
    confidence: float | None = None
    lineage_json: dict[str, Any] | None = None
    nulls: Sequence[bool] | None = None
    null_lineage_json: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if len(self.feature_ids) != len(self.values):
            raise ValueError("feature_ids and values must have identical lengths")
        if self.nulls is not None and len(self.nulls) != len(self.values):
            raise ValueError("nulls and values must have identical lengths")
        if self.quality_flag == "null":
            raise ValueError("columnar batches do not encode null values")
        object.__setattr__(
            self, "quality_flag", _QUALITY_FLAG.validate_python(self.quality_flag)
        )
        object.__setattr__(
            self, "confidence", _CONFIDENCE.validate_python(self.confidence)
        )
        if self.nulls is not None:
            import numpy as np

            mask = np.asarray(self.nulls)
            if mask.ndim != 1 or (len(mask) and mask.dtype.kind != "b"):
                raise ValueError("nulls must be a one-dimensional boolean mask")

    def __len__(self) -> int:
        return len(self.feature_ids)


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
    "FeatureAttributeInput",
    "FeatureInput",
    "IndicatorContext",
    "IndicatorResultInput",
    "IndicatorResultBatch",
    "IndicatorResultRow",
    "InputBase",
    "ObservationInput",
    "ParameterInput",
    "value_type_python_types",
]
