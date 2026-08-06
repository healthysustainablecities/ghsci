"""Per-indicator method/parameter configuration (Layer-B intent).

This is a **separate config surface** from the loader/pipeline sections
(``region``, ``street_network``, ``sample_points``, ``poi``): those configure
*loaders*, whereas the knobs here are per *indicator* (each indicator declares
its own Pydantic ``parameters`` model — see ``@indicator(parameters=...)``).

The indicator set is unified — **one slug per metric**. Wherever v2's
computation can diverge from the published GHSCI methodology (binary vs
soft-threshold access, sum vs weighted-mean daily-living, within-city vs
benchmark walkability, percent vs fraction, ``sample_point_snap`` …) the choice
is a **parameter ``override``** on that slug.
Defaults reproduce the published methodology; the modern alternatives are opt-in
override values. ``disabled`` simply skips a slug entirely (it is not a
variant selector — there are no ``__legacy`` twins).

Permissive by design at authoring time (the draft stores partial config); each
override is validated against the target indicator's parameter schema at apply /
indicator-run time (``resolve_indicator_run_args`` →
``ghsci.indicators.config.indicator_params_by_slug``).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class IndicatorSettings(BaseModel):
    """Per-indicator method/parameter configuration."""

    model_config = _CONFIG

    overrides: dict[str, dict[str, Any]] = Field(default_factory=dict)
    """Per-indicator parameter overrides, keyed by indicator slug:
    ``{slug: {param: value}}``. Each value overrides that indicator's parameter
    defaults; unspecified params keep their (published) defaults. Validated
    against the indicator's parameter schema at apply (an unknown slug, unknown
    param, or bad value fails there). Example — opt into the modern soft-threshold
    score and nearest-node snap: ``{"sp_access_fresh_food_market_score":
    {"scoring": "soft_threshold"}, "sp_distance_fresh_food_market_m":
    {"sample_point_snap": "nearest_node"}}``. Each item of
    ``GET /api/v1/projects/{project_id}/indicators`` carries that slug's
    ``parameters_schema`` (JSON Schema 2020-12) — the options and their defaults.
    (``/api/v1/catalog/indicators`` is a *planned* surface, not routed in v1.)"""

    disabled: list[str] = Field(default_factory=list)
    """Indicator slugs to NOT compute. A disabled slug never schedules, and its
    prior result_sets are never consumed: an indicator that *requires* it is
    cascaded out of the run at plan time; an indicator whose input on it is
    *optional* still computes, resolving that input to the absent-fallback
    (e.g. ``sp_access_pt_any_score`` falls back to OSM-only) — never to the
    disabled slug's frozen prior results. (Not a variant selector — the catalog
    is one unified set with no ``__legacy`` twins.)"""
