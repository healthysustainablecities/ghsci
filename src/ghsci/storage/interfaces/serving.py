"""``ServingRepository`` — read-only access to the ``serving`` schema.

The architecture (06_CANONICAL_DATA_MODEL.md "Serving views") names a
small set of views that are the supported read contract for APIs and
tile services. Repositories return Pydantic rows from those views;
implementations may project from raw curated tables, indexed views,
or materialized snapshots — backend-specific.

Backend handle is project-scoped, so no ``project_id`` parameter.
"""

from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import FeatureId, ScenarioId


class ServingComparisonRow(BaseModel):
    """One feature's value in the baseline and in a scenario."""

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

    def list_indicator_compare(
        self,
        *,
        indicator_slug: str,
        scenario_id: ScenarioId,
        network_mode: str,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[ServingComparisonRow]:
        """Every feature in both current results, the baseline's and the scenario's, by
        id. Raises ``GridLayerUnavailable`` when a layer cannot be read."""


__all__ = [
    "ServingComparisonRow",
    "ServingRepository",
]
