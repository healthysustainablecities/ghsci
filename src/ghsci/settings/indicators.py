"""Per-indicator method/parameter configuration (Layer-B intent).

This is a **separate config surface** from the loader/pipeline sections
(``region``, ``street_network``, ``sample_points``, ``poi``): those configure
*loaders*, whereas the knobs here are per *indicator* (each indicator declares
its own Pydantic ``parameters`` model — see ``@indicator(parameters=...)``).

The indicator set is unified — **one slug per metric**. Wherever v2's
computation can diverge from the published GHSCI methodology (sum vs weighted-mean
daily-living, within-city vs benchmark walkability, ``sample_point_snap`` …) the choice
is a **parameter ``override``** on that slug.
Defaults reproduce the published methodology; the modern alternatives are opt-in
override values. ``display`` says, per published metric, whether Analysis lists
it; every indicator is computed whatever it says.

Permissive by design at authoring time (the draft stores partial config); each
override is validated against the target indicator's parameter schema at apply /
indicator-run time (``resolve_indicator_run_args`` →
``ghsci.indicators.config.indicator_params_by_slug``).
"""

from __future__ import annotations

from typing import Any, Literal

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
    param, or bad value fails there). Example — the nearest-node snap:
    ``{"sp_distance_fresh_food_market_m": {"sample_point_snap": "nearest_node"}}``.
    Each item of
    ``GET /api/v1/projects/{project_id}/indicators`` carries that slug's
    ``parameters_schema`` (JSON Schema 2020-12) — the options and their defaults.
    (``/api/v1/catalog/indicators`` is a *planned* surface, not routed in v1.)"""

    display: dict[str, Literal["shown", "hidden"]] = Field(default_factory=dict)
    """Per published metric (the key ``GET /api/v1/catalog/metrics`` gives each
    item), whether Analysis lists it: ``shown`` or ``hidden``. Both are computed and
    downloadable. Only choices that differ from the code default are stored; an
    absent key is the default. Changes no fingerprint. A key of no
    published metric is ignored."""
