"""``Threshold`` — the single config value-object for an ingestion filter.

A layer that supports filtering holds one ``threshold`` field of this type. It is
the UI's checkbox (``enabled``) + value: when enabled, the layer's Filter phase
drops features whose filtered attribute is below ``value``. See
``05_DATA_PIPELINE.md`` "Filter phase" and ``loaders/filters.py``.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator


class Threshold(BaseModel):
    """A configurable minimum-value filter. ``enabled=False`` (default) is off —
    the layer keeps every feature. When enabled, features whose filtered
    attribute is ``< value`` are dropped in the Filter phase.

    ``on_missing`` decides what happens to a feature that does not carry the
    filtered attribute at all: ``"keep"`` (default — don't drop on an absent
    optional attribute) or ``"drop"`` (a missing value can't meet the minimum, so
    treat it as failing the gate). A layer whose attribute can legitimately be
    absent — e.g. a sample-point origin outside the population grid carries no
    ``cell_population`` — exposes this as an advanced choice."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    value: float | None = None
    on_missing: Literal["keep", "drop"] = "keep"

    @model_validator(mode="after")
    def _enabled_requires_finite_value(self) -> Threshold:
        # An enabled threshold with no value would silently keep everything — a
        # dead toggle. Require a value so the filter is never inert by accident.
        if self.enabled and self.value is None:
            raise ValueError("threshold is enabled but has no value")
        # NaN/inf would make the >= comparison nonsensical (drop-all or keep-all).
        if self.value is not None and not math.isfinite(self.value):
            raise ValueError(f"threshold value must be finite; got {self.value!r}")
        return self


__all__ = ["Threshold"]
