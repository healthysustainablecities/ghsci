"""Tier 1 — ``@indicator`` decorator-time validation + manifest projection.

Per ``08_INDICATOR_AUTHORING.md`` decorator surface and
``09_INDICATOR_LIFECYCLE.md`` validation surfaces (surface 1 only;
sync-time / plan-time / run-time are tested elsewhere).
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from ghsci.indicators import (
    AssetInput,
    FeatureInput,
    IndicatorRegistry,
    IndicatorResultInput,
    ObservationInput,
    ParameterInput,
    indicator,
)
from ghsci.indicators.decorator import IndicatorDefinitionError
from ghsci.indicators.registry import IndicatorRegistryError


@pytest.mark.decorator
def test_indicator_stamps_spec_on_function() -> None:
    @indicator(
        slug="pop_per_sqkm",
        name="Population per square km",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        unit="people_per_km2",
        inputs={
            "pop": ObservationInput(attribute_key="population_total"),
            "cells": FeatureInput(feature_type_slug="grid_cell"),
        },
    )
    def kernel(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
        return iter([])

    spec = kernel.__indicator_spec__
    assert spec.slug == "pop_per_sqkm"
    assert spec.computation_kind == "direct"
    assert set(spec.inputs.keys()) == {"pop", "cells"}
    assert spec.implementation_ref.endswith("kernel")


@pytest.mark.decorator
def test_indicator_rejects_invalid_slug() -> None:
    with pytest.raises(IndicatorDefinitionError, match="snake_case"):

        @indicator(
            slug="Pop-Per-SqKm",
            name="x",
            computation_kind="direct",
            result_grain="grid_cell",
            value_type="numeric",
            inputs={"a": FeatureInput(feature_type_slug="grid_cell")},
        )
        def _kernel(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
            return iter([])


@pytest.mark.decorator
def test_indicator_rejects_empty_inputs() -> None:
    with pytest.raises(IndicatorDefinitionError, match="at least one input"):

        @indicator(
            slug="empty_inputs",
            name="x",
            computation_kind="direct",
            result_grain="grid_cell",
            value_type="numeric",
            inputs={},
        )
        def _kernel(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
            return iter([])


@pytest.mark.decorator
def test_indicator_direct_forbids_indicator_result_input() -> None:
    """Per ``09_INDICATOR_LIFECYCLE.md`` computation_kind consistency."""
    with pytest.raises(IndicatorDefinitionError, match="forbids"):

        @indicator(
            slug="bad_direct",
            name="x",
            computation_kind="direct",
            result_grain="grid_cell",
            value_type="numeric",
            inputs={
                "u": IndicatorResultInput(dependency_indicator_slug="other"),
            },
        )
        def _kernel(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
            return iter([])


@pytest.mark.decorator
def test_indicator_composite_requires_indicator_result_input() -> None:
    with pytest.raises(IndicatorDefinitionError, match="requires"):

        @indicator(
            slug="bad_composite",
            name="x",
            computation_kind="composite",
            result_grain="grid_cell",
            value_type="numeric",
            inputs={
                "f": FeatureInput(feature_type_slug="grid_cell"),
            },
        )
        def _kernel(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
            return iter([])


# ---- Registry projection / manifest ---------------------------------


class _Params(BaseModel):
    threshold: float = 0.5


@pytest.mark.decorator
def test_indicator_registry_to_manifest_projects_all_input_kinds() -> None:
    """Every ``Input`` subtype must land on the right ``input_kind``
    column in ``IndicatorInputRow``."""
    reg = IndicatorRegistry()

    @indicator(
        slug="kitchen_sink",
        name="x",
        description="all input kinds",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        inputs={
            "feat": FeatureInput(feature_type_slug="grid_cell"),
            "obs": ObservationInput(attribute_key="population_total"),
            "up": IndicatorResultInput(
                dependency_indicator_slug="other_indicator", weight=2.0
            ),
            "asset": AssetInput(asset_role="population_cog", format="cog"),
            "param": ParameterInput(parameter_key="threshold"),
        },
        parameters=_Params,
    )
    def _kernel(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
        return iter([])

    reg.register(_kernel)
    manifest = reg.to_manifest()

    assert {d.slug for d in manifest.definitions} == {"kitchen_sink"}
    by_alias = {row.input_alias: row for row in manifest.inputs}
    assert by_alias["feat"].input_kind == "feature"
    assert by_alias["feat"].feature_type_slug == "grid_cell"
    assert by_alias["obs"].input_kind == "observation"
    assert by_alias["obs"].observation_attribute_key == "population_total"
    assert by_alias["up"].input_kind == "indicator_result"
    assert by_alias["up"].dependency_indicator_slug == "other_indicator"
    assert by_alias["asset"].input_kind == "asset"
    assert by_alias["asset"].asset_role == "population_cog"
    assert by_alias["param"].input_kind == "parameter"

    # IndicatorResultInput projects an IndicatorDependencyRow.
    assert len(manifest.dependencies) == 1
    dep = manifest.dependencies[0]
    assert dep.indicator_slug == "kitchen_sink"
    assert dep.depends_on_slug == "other_indicator"
    assert dep.weight == 2.0

    # Pydantic-generated parameters JSON Schema lands on the
    # definition row.
    [defn] = manifest.definitions
    assert "threshold" in defn.parameters_json["properties"]


@pytest.mark.decorator
def test_indicator_manifest_hash_is_deterministic() -> None:
    """Same registry contents → same hash, regardless of insertion
    order. Sync's idempotency contract depends on this."""

    def _build_registry(order: list[str]) -> IndicatorRegistry:
        reg = IndicatorRegistry()
        for slug in order:
            # Use a unique kernel per slug so register() is happy.
            @indicator(
                slug=slug,
                name=slug,
                computation_kind="direct",
                result_grain="grid_cell",
                value_type="numeric",
                inputs={
                    "f": FeatureInput(feature_type_slug="grid_cell"),
                },
            )
            def _k(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
                return iter([])

            # The decorator already wrote into the global registry —
            # transplant it into our local one and clear the slug
            # from global to keep this test isolated.
            from ghsci.indicators import indicator_registry as global_reg

            reg.register(global_reg.get(slug))
            global_reg.unregister(slug)
        return reg

    h1 = _build_registry(["a_one", "b_two"]).to_manifest().manifest_hash
    h2 = _build_registry(["b_two", "a_one"]).to_manifest().manifest_hash
    assert h1 == h2


@pytest.mark.decorator
def test_indicator_registry_rejects_duplicate_slug() -> None:
    @indicator(
        slug="dup_slug_test",
        name="x",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        inputs={"f": FeatureInput(feature_type_slug="grid_cell")},
    )
    def kernel_a(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
        return iter([])

    # The decorator's auto-register has already happened; a second
    # decoration with the same slug + a different function must fail.
    with pytest.raises(IndicatorRegistryError, match="already registered"):

        @indicator(
            slug="dup_slug_test",
            name="x",
            computation_kind="direct",
            result_grain="grid_cell",
            value_type="numeric",
            inputs={"f": FeatureInput(feature_type_slug="grid_cell")},
        )
        def kernel_b(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
            return iter([])

    # Cleanup so this test is repeatable.
    from ghsci.indicators import indicator_registry

    indicator_registry.unregister(kernel_a)


# ---- projection × grouped_by mutual exclusion (input-level) ----------


@pytest.mark.decorator
def test_feature_input_rejects_projection_with_grouping_or_aggregation() -> None:
    with pytest.raises(ValidationError, match="cannot be combined"):
        FeatureInput(
            feature_type_slug="grid_cell",
            projection="ids",
            grouped_by="region",
        )
    with pytest.raises(ValidationError, match="mutually exclusive"):
        FeatureInput(
            feature_type_slug="grid_cell",
            projection="ids",
            aggregation="count",
            grouped_by="region",
        )


@pytest.mark.decorator
def test_feature_count_aggregation_requires_grouping() -> None:
    with pytest.raises(ValidationError, match="requires grouped_by"):
        FeatureInput(feature_type_slug="grid_cell", aggregation="count")


@pytest.mark.decorator
def test_observation_input_rejects_projection_with_grouped_by() -> None:
    with pytest.raises(ValidationError, match="mutually exclusive"):
        ObservationInput(
            attribute_key="population_total",
            projection="values",
            grouped_by="region",
        )


@pytest.mark.decorator
def test_indicator_result_input_rejects_projection_with_grouped_by() -> None:
    with pytest.raises(ValidationError, match="mutually exclusive"):
        IndicatorResultInput(
            dependency_indicator_slug="sp_x_score",
            projection="values",
            grouped_by="grid_cell",
        )


@pytest.mark.decorator
def test_indicator_result_input_rejects_projection_with_aggregation() -> None:
    with pytest.raises(ValidationError, match="mutually exclusive"):
        IndicatorResultInput(
            dependency_indicator_slug="sp_x_score",
            projection="values",
            aggregation="mean",
        )


# ---- weighted_mean weight_input contract (spec-level) ----------------


@pytest.mark.decorator
def test_weighted_mean_requires_weight_input() -> None:
    with pytest.raises(IndicatorDefinitionError, match="requires weight_input"):

        @indicator(
            slug="rollup_missing_weight",
            name="x",
            computation_kind="composite",
            result_grain="region",
            value_type="numeric",
            inputs={
                "cell_value": IndicatorResultInput(
                    dependency_indicator_slug="sp_x_score",
                    grouped_by="region",
                    aggregation="weighted_mean",
                ),
            },
        )
        def _kernel(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
            return iter([])


@pytest.mark.decorator
def test_weighted_mean_weight_input_must_be_observation() -> None:
    with pytest.raises(IndicatorDefinitionError, match="must be an ObservationInput"):

        @indicator(
            slug="rollup_bad_weight_kind",
            name="x",
            computation_kind="composite",
            result_grain="region",
            value_type="numeric",
            inputs={
                "cell_value": IndicatorResultInput(
                    dependency_indicator_slug="sp_x_score",
                    grouped_by="region",
                    aggregation="weighted_mean",
                    weight_input="other",
                ),
                # Wrong kind: a weight must be an ObservationInput.
                "other": IndicatorResultInput(
                    dependency_indicator_slug="sp_y_score",
                ),
            },
        )
        def _kernel(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
            return iter([])


@pytest.mark.decorator
def test_weighted_mean_weight_input_requires_feature_type_slug() -> None:
    """The weighted-mean join needs the weight observations' feature type;
    catching a missing ``feature_type_slug`` at authoring (import) beats the
    former compute-time worker error."""
    with pytest.raises(IndicatorDefinitionError, match="feature_type_slug"):

        @indicator(
            slug="rollup_weight_missing_type",
            name="x",
            computation_kind="composite",
            result_grain="region",
            value_type="numeric",
            inputs={
                "cell_value": IndicatorResultInput(
                    dependency_indicator_slug="sp_x_score",
                    grouped_by="region",
                    aggregation="weighted_mean",
                    weight_input="cell_population",
                ),
                "cell_population": ObservationInput(
                    attribute_key="population_total",
                ),
            },
        )
        def _kernel(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
            return iter([])


@pytest.mark.decorator
def test_weighted_mean_with_valid_observation_weight_is_accepted() -> None:
    @indicator(
        slug="rollup_valid_weight",
        name="x",
        computation_kind="composite",
        result_grain="region",
        value_type="numeric",
        inputs={
            "cell_value": IndicatorResultInput(
                dependency_indicator_slug="sp_x_score",
                grouped_by="region",
                aggregation="weighted_mean",
                weight_input="cell_population",
            ),
            "cell_population": ObservationInput(
                attribute_key="population_total",
                feature_type_slug="grid_cell",
            ),
        },
    )
    def kernel(ctx: Any, inputs: Any, params: Any) -> Any:  # pragma: no cover
        return iter([])

    assert kernel.__indicator_spec__.slug == "rollup_valid_weight"

    from ghsci.indicators import indicator_registry

    indicator_registry.unregister(kernel)
