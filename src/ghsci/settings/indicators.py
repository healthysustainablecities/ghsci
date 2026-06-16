"""Per-indicator method/parameter configuration (Layer-B intent).

This is a **separate config surface** from the loader/pipeline sections
(``region``, ``street_network``, ``sample_points``, ``poi``): those configure
*loaders*, whereas the knobs here are per *indicator* (each indicator declares
its own Pydantic ``parameters`` model — see ``@indicator(parameters=...)``).

Wherever v2's indicator computation can diverge from legacy GHSCI v0, the choice
is selectable here:

- **Internal-method switches** — same indicator, different algorithm (e.g.
  ``density_formula``, ``sample_point_snap``) — are parameter ``overrides``.
- **Different-output variants** — a different formula/value-range lives under a
  separate ``__legacy`` slug (the "different formula → different slug" rule); the
  switch is ``disabled`` (variant selection: turn the modern slug off to keep
  only its ``__legacy`` counterpart, or vice versa).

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
    defaults; unspecified params keep their (modern) defaults. Validated against
    the indicator's parameter schema at apply (an unknown slug, unknown param, or
    bad value fails there). Example — match legacy for a distance producer:
    ``{"sp_distance_fresh_food_market_m": {"accessibility_distance_m": 500,
    "sample_point_snap": "two_node_interpolation"}}``. See the indicator catalog
    (``GET /catalog/indicators``) for each slug's schema + options."""

    disabled: list[str] = Field(default_factory=list)
    """Indicator slugs to NOT compute (variant selection). Use to choose between
    a modern indicator and its ``__legacy`` counterpart — e.g. disable
    ``sp_access_fresh_food_market_score`` to keep only the binary
    ``sp_access_fresh_food_market_score__legacy``. A disabled slug (and anything
    that depends only on it) is dropped from the schedulable set."""
