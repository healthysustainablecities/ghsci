"""``ServingRepository`` — read-only access to the ``serving`` schema.

The architecture (06_CANONICAL_DATA_MODEL.md "Serving views") names a
small set of views that are the supported read contract for APIs and
tile services. Repositories return Pydantic rows from those views;
implementations may project from raw curated tables, indexed views,
or materialized snapshots — backend-specific.

Backend handle is project-scoped, so no ``project_id`` parameter.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import (
    FeatureId,
    IndicatorResultSetId,
    ScenarioId,
)


class ServingFeatureRow(BaseModel):
    """``serving.feature_v`` — feature + canonical attributes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_id: FeatureId
    type_slug: str
    geometry_wkb_hex: str
    attributes_json: dict[str, Any] = {}


class ServingIndicatorResultRow(BaseModel):
    """``serving.indicator_result_current_v`` — current-only result rows."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_id: FeatureId
    indicator_slug: str
    result_set_id: IndicatorResultSetId
    network_mode: str
    value_numeric: float | None = None
    value_text: str | None = None
    value_json: dict[str, Any] | list[Any] | None = None
    unit: str | None = None
    quality_flag: str = "ok"
    computed_at: datetime


class ServingComparisonRow(BaseModel):
    """``serving.indicator_result_compare_v`` — baseline-vs-scenario row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_id: FeatureId
    indicator_slug: str
    baseline_value_numeric: float | None = None
    scenario_value_numeric: float | None = None
    baseline_value_json: dict[str, Any] | list[Any] | None = None
    scenario_value_json: dict[str, Any] | list[Any] | None = None
    delta_numeric: float | None = None
    scenario_id: ScenarioId


class ServingRepository(Protocol):
    """Paginated, scenario-aware reads over ``serving.*``."""

    def list_features(
        self,
        *,
        feature_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingFeatureRow]:
        """Reads ``serving.feature_v``."""

    def list_current_indicator_results(
        self,
        *,
        indicator_slug: str,
        network_mode: str,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingIndicatorResultRow]:
        """Reads ``serving.indicator_result_current_v``."""

    def list_indicator_compare(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId,
        network_mode: str,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingComparisonRow]:
        """Reads ``serving.indicator_result_compare_v`` for one scenario."""


__all__ = [
    "ServingComparisonRow",
    "ServingFeatureRow",
    "ServingIndicatorResultRow",
    "ServingRepository",
]
