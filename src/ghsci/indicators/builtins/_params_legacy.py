"""Legacy parameter models for ``__legacy`` indicator variants.

Per ``docs/architecture/M10_LEGACY_PARITY_PLAN.md``: legacy
indicators reproduce the formulas actually used in the published
GHSCI 25-city study (Liu et al. 2022 + the v0 codebase). Their
parameter shapes differ from the modern variants where the
modernization changed the formula's tunables.

These models are SEPARATE from the modern ``_params.py`` so:
1. The two contracts can evolve independently — modernizations
   to ``AccessScoreParams`` (e.g. new slope semantics) don't
   accidentally change the legacy parity baseline.
2. Reading a legacy indicator's spec, you see exactly the legacy
   knobs (no ``slope`` for binary, no ``weights`` for sum, etc).
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, field_validator


class AccessScoreLegacyParams(BaseModel):
    """Binary accessibility score parameters (legacy v0).

    Used by all 8 Family 1 ``__legacy`` indicators. Default
    ``threshold_m=500`` matches the legacy GHSCI v0 catalog +
    Liu et al. 2022 25-city study.

    NO ``slope`` parameter — that's a soft-threshold concept. The
    binary formula is shape-fixed: 1 if d ≤ threshold_m else 0.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    threshold_m: int = 500

    @field_validator("threshold_m")
    @classmethod
    def _threshold_positive(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("threshold_m must be positive")
        return v


class DailyLivingLegacyParams(BaseModel):
    """Sum-of-3 binary daily-living parameters (legacy v0).

    Used by ``sp_daily_living_score__legacy``. Reproduces the
    legacy v0 formula:
        sp_daily_living_score = sum of [
            sp_access_fresh_food_market_score__legacy,
            sp_access_convenience_score__legacy,
            sp_access_pt_any_score__legacy,
        ]
    Range 0–3 (sum of three binary scores).

    NO ``weights`` parameter — the legacy formula is unweighted
    sum. NO ``components`` parameter — the legacy formula is
    fixed at exactly these three. If an operator wants different
    components or weighting, the modern ``sp_daily_living_score``
    is the right slug (with ``DailyLivingParams``).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)


class WalkabilityLegacyParams(BaseModel):
    """Within-city z-score-sum walkability parameters (legacy v0).

    Used by ``sp_walkability_index__legacy``. Reproduces the
    legacy v0 formula:
        for each component (pop_density, intersection_density,
                           daily_living):
            z = (x - x.mean()) / x.std()  # mean/sd over THIS city's SPs
        sp_walkability_index = sum(z across components)

    NO benchmark observation — the reference is the city's own
    distribution. NO ``benchmark_attribute_key`` parameter. Operators
    wanting cross-city normalization use the modern
    ``sp_walkability_index`` (with ``WalkabilityParams``).

    ``component_aliases`` documents which kernel input alias maps
    to which catalog component name; defaults match legacy.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)


# Pydantic v2's ``field_validator`` cannot be applied to fields that
# don't exist; the legacy models above use defaults frozen at the
# class level rather than per-field validators. Numeric guards live
# in the kernels themselves (math.isfinite, etc.).

_ = math  # keep math available without pyflakes complaints


__all__ = [
    "AccessScoreLegacyParams",
    "DailyLivingLegacyParams",
    "WalkabilityLegacyParams",
]
