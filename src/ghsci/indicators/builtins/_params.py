"""Shared Pydantic parameter models for v1 builtin indicators.

Per ``docs/architecture/M10_INDICATOR_DESIGN.md`` §6: parameter
models are centralized so per-project overrides flow uniformly
across families. Each model is Pydantic v2 strict
(``extra='forbid'``, frozen) per the project-wide convention.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator


class AccessScoreParams(BaseModel):
    """Accessibility score parameters (all 8 Family 1 indicators).

    ``scoring`` selects the method: ``"binary"`` (1 if d ≤ threshold_m else 0 —
    the **published GHSCI 1000-city / legacy v0 method**, the default so
    out-of-the-box numbers match the reference table) or ``"soft_threshold"``
    (Higgs et al. 2019 sigmoid — opt-in). ``slope`` applies only to
    soft-threshold. Defaults match GHSCI v0: ``threshold_m=500`` (m),
    ``slope=5.0``.

    Operators may override per-project via the standard parameter
    override surface (``ProjectConfig.indicators.overrides``); the catalog
    defaults still apply if no override is set.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    scoring: Literal["binary", "soft_threshold"] = "binary"
    threshold_m: int = 500
    slope: float = 5.0
    """Sigmoid steepness — used only when ``scoring="soft_threshold"``."""

    @field_validator("threshold_m")
    @classmethod
    def _threshold_positive(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("threshold_m must be positive")
        return v

    @field_validator("slope")
    @classmethod
    def _slope_positive_and_finite(cls, v: float) -> float:
        if not math.isfinite(v) or v <= 0:
            raise ValueError("slope must be positive and finite")
        return v


class _WalkingThresholdParams(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )


class PopulationDensityThresholdParams(_WalkingThresholdParams):
    """The neighbourhood population density a cell must reach to be flagged."""

    threshold: PositiveInt = Field(default=5700, title="People per km²")
    """A neighbourhood counts when it has at least this many people per km². The
    default, 5,700, is the published threshold for an 80% probability of walking for
    transport (Cerin et al. 2022)."""


class IntersectionDensityThresholdParams(_WalkingThresholdParams):
    """The neighbourhood intersection density a cell must reach to be flagged."""

    threshold: PositiveInt = Field(default=100, title="Intersections per km²")
    """A neighbourhood counts when it has at least this many street intersections per
    km². The default, 100, is the published threshold for an 80% probability of
    walking for transport (Cerin et al. 2022)."""


class DailyLivingParams(BaseModel):
    """Daily-living composite parameters (Family 3.2).

    ``formula`` selects the method: ``"sum"`` (the **published GHSCI / legacy v0
    method**, the default — unweighted sum of three binary components:
    fresh_food_market + convenience + pt_any, range 0–3; ``weights`` +
    ``public_open_space_any`` are ignored under ``sum``) or ``"weighted_mean"``
    (weighted mean of the four components in ``weights``, range [0, 1] —
    opt-in).

    Under ``weighted_mean``, ``weights`` defaults to equal weights across the
    four components; operators rebalance per-project. All weights must be
    non-negative; the kernel rejects sum<=0.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    formula: Literal["sum", "weighted_mean"] = "sum"
    weights: dict[str, float] = Field(
        default_factory=lambda: {
            "fresh_food_market": 0.25,
            "convenience": 0.25,
            "pt_any": 0.25,
            "public_open_space_any": 0.25,
        }
    )

    @field_validator("weights")
    @classmethod
    def _weights_finite_nonneg_and_total_positive(
        cls, v: dict[str, float]
    ) -> dict[str, float]:
        if not v:
            raise ValueError("weights must not be empty")
        for alias, w in v.items():
            if not math.isfinite(w) or w < 0:
                raise ValueError(
                    f"weight for {alias!r} must be finite and non-negative, got {w}"
                )
        if sum(v.values()) <= 0:
            raise ValueError("sum(weights) must be positive")
        return v


class WalkabilityParams(BaseModel):
    """Walkability z-score-sum parameters (Family 3.3).

    ``component_aliases`` is the explicit boundary between catalog
    component names (matching the keys inside the benchmark
    observation's ``value_json`` — e.g. "pop_density") and the
    per-decorator input aliases (carrying the kernel's
    IndicatorResultInput rows). The kernel reads benchmark stats
    by component name and reads values from
    ``input_rows_by_alias[component_aliases[component]]``.

    Defaults match the legacy GHSCI v0 walkability index components:
    ``pop_density``, ``intersection_density``, ``daily_living``;
    each maps to its same-named decorator alias.

    ``reference`` selects the z-score reference: ``"within_city"`` (the
    **published GHSCI / legacy v0 method**, the default — z vs THIS city's own
    sample-point mean/sd; no benchmark observation read) or ``"benchmark"`` (z
    vs the bundled 25-city Boeing et al. benchmark observation, enabling cross-city
    comparison — opt-in).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    reference: Literal["within_city", "benchmark"] = "within_city"
    component_aliases: dict[str, str] = Field(
        default_factory=lambda: {
            "pop_density": "pop_density",
            "intersection_density": "intersection_density",
            "daily_living": "daily_living",
        }
    )

    @field_validator("component_aliases")
    @classmethod
    def _component_aliases_nonempty_and_unique(
        cls, v: dict[str, str]
    ) -> dict[str, str]:
        if not v:
            raise ValueError("component_aliases must not be empty")
        for component, alias in v.items():
            if not component.strip():
                raise ValueError("component name must be non-empty")
            if not alias.strip():
                raise ValueError(
                    f"input alias for component={component!r} must be non-empty"
                )
        # Aliases must be unique — the kernel reads each alias's
        # rows once; aliasing two components onto the same input
        # would silently use the same rows for both terms.
        if len(set(v.values())) != len(v):
            raise ValueError(
                f"component_aliases values must be unique (got {sorted(v.values())!r})"
            )
        return v


__all__ = [
    "AccessScoreParams",
    "DailyLivingParams",
    "IntersectionDensityThresholdParams",
    "PopulationDensityThresholdParams",
    "WalkabilityParams",
]
