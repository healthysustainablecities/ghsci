"""``IndicatorCatalogRepository`` — synced from the ``@indicator`` registry.

Owns ``curated.indicator_definition`` / ``_input`` / ``_dependency``.
Sync is idempotent via the manifest hash (per
``09_INDICATOR_LIFECYCLE.md``); cycle attempts in the dependency
graph raise ``CycleDetectedError``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

# ValueType is the same closed enum used on observations + results;
# import the single source of truth so the indicator catalog inherits
# the same vocabulary.
from ghsci.storage.interfaces.observation import ValueType

IndicatorStatus = Literal["active", "deprecated", "experimental"]
ComputationKind = Literal["direct", "derived", "composite"]
InputKind = Literal[
    "feature",
    "feature_attribute",
    "observation",
    "indicator_result",
    "asset",
    "parameter",
]
AggregationMethod = Literal["sum", "mean", "median", "min", "max", "weighted_mean"]


class IndicatorDefinitionRow(BaseModel):
    """One row from ``curated.indicator_definition``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    name: str
    description: str | None = None
    category: str | None = None
    version: str
    status: IndicatorStatus
    computation_kind: ComputationKind
    implementation_ref: str
    result_grain: str
    applies_to: list[str] = []
    value_type: ValueType
    unit: str | None = None
    valid_min: float | None = None
    valid_max: float | None = None
    aggregation_method: AggregationMethod | None = None
    parameters_json: dict[str, Any] = {}
    materializations_json: dict[str, Any] = {}
    metadata_json: dict[str, Any] = {}
    synced_at: datetime


class IndicatorInputRow(BaseModel):
    """One row from ``curated.indicator_input``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    indicator_slug: str
    input_alias: str
    input_kind: InputKind
    required: bool = True
    feature_type_slug: str | None = None
    observation_attribute_key: str | None = None
    feature_attribute_key: str | None = None
    """The ``curated.feature.attributes_json`` key a ``feature_attribute`` input reads.

    Its own column, not a second tenant of ``observation_attribute_key``: the two name
    keys in different tables, and collapsing them would make the catalog unable to say
    which one an input meant."""
    dependency_indicator_slug: str | None = None
    asset_role: str | None = None
    cardinality: Literal["one", "many"] = "many"
    filters_json: dict[str, Any] = {}
    metadata_json: dict[str, Any] = {}


class IndicatorDependencyRow(BaseModel):
    """One row from ``curated.indicator_dependency``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    indicator_slug: str
    depends_on_slug: str
    dependency_role: str | None = None
    weight: float | None = None
    metadata_json: dict[str, Any] = {}


class CatalogManifest(BaseModel):
    """Bundle the catalog sync writes atomically."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    definitions: list[IndicatorDefinitionRow]
    inputs: list[IndicatorInputRow]
    dependencies: list[IndicatorDependencyRow]
    manifest_hash: str


class IndicatorCatalogRepository(Protocol):
    """Catalog-sync surface for the ``@indicator`` registry."""

    def sync(self, manifest: CatalogManifest) -> None:
        """Atomic upsert of ``definition``/``input``/``dependency`` rows.

        Idempotent on ``manifest_hash``. Cycle in the dependency graph
        raises ``CycleDetectedError``; partial failure raises
        ``CatalogSyncError`` and rolls back.
        """

    def list_active(self) -> list[IndicatorDefinitionRow]:
        """All ``status='active'`` indicators (slug-ordered)."""

    def get(self, slug: str) -> IndicatorDefinitionRow:
        """Single-indicator detail. Raises ``NotFoundError``."""

    def list_inputs(self, slug: str) -> list[IndicatorInputRow]:
        """All declared inputs for ``slug``."""

    def list_dependencies(self, slug: str) -> list[IndicatorDependencyRow]:
        """Direct dependencies (``depends_on_slug`` rows)."""


__all__ = [
    "AggregationMethod",
    "CatalogManifest",
    "ComputationKind",
    "IndicatorCatalogRepository",
    "IndicatorDefinitionRow",
    "IndicatorDependencyRow",
    "IndicatorInputRow",
    "IndicatorStatus",
    "InputKind",
]
