"""Shared Pydantic parameter models for v1 builtin indicators.

Per ``docs/architecture/M10_INDICATOR_DESIGN.md`` §6: parameter
models are centralized so per-project overrides flow uniformly
across families. Each model is Pydantic v2 strict
(``extra='forbid'``, frozen) per the project-wide convention.
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AccessScoreParams(BaseModel):
    """Soft-threshold accessibility score parameters.

    Used by all 8 Family 1 indicators (sample-point access scores).
    Defaults match Higgs et al. 2019 + GHSCI v0:
    ``threshold_m=500`` (m), ``slope=5.0``.

    Operators may override per-project via the standard parameter
    override surface (``ProjectConfig.indicators.<slug>.parameters``);
    the catalog defaults still apply if no override is set.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    threshold_m: int = 500
    slope: float = 5.0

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


class DailyLivingParams(BaseModel):
    """Weights for the daily-living composite (Family 3.2).

    Default = equal weights across the four components
    (fresh_food_market, convenience, pt_any, public_open_space_any).

    Operators rebalance per-project for studies that emphasize one
    component (e.g. weighting public transport higher in dense
    cities). All weights must be non-negative; the kernel rejects
    sum<=0.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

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

    Holds two operator-tunable surfaces:

    1. ``benchmark_attribute_prefix`` — the prefix on the benchmark
       feature's observation attribute keys
       (``f"{prefix}_{component_name}_mean"`` / ``..._sd``).
    2. ``component_aliases`` — explicit boundary between catalog
       component names (which match the bundled reference dataset's
       attribute keys, e.g. "pop_density") and the per-decorator
       input aliases (which carry the kernel's IndicatorResultInput
       rows). The kernel reads benchmark stats by component name
       and reads values from
       ``input_rows_by_alias[component_aliases[component]]``.

    Defaults match the legacy GHSCI v0 walkability index components:
    ``pop_density``, ``intersection_density``, ``daily_living``;
    each maps to its same-named decorator alias.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    benchmark_attribute_prefix: str = "walkability_z_reference"
    component_aliases: dict[str, str] = Field(
        default_factory=lambda: {
            "pop_density": "pop_density",
            "intersection_density": "intersection_density",
            "daily_living": "daily_living",
        }
    )

    @field_validator("benchmark_attribute_prefix")
    @classmethod
    def _prefix_nonempty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("benchmark_attribute_prefix must be non-empty")
        return v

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
    "WalkabilityParams",
]
