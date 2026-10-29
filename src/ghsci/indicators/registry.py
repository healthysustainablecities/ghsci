"""Process-global indicator registry.

Per ``docs/architecture/09_INDICATOR_LIFECYCLE.md`` "Catalog sync":
the Python registry is the **authoring source of truth** in v1. The
catalog tables (``curated.indicator_definition`` etc.) are a
projection of registered definitions. ``IndicatorRegistry.to_manifest``
builds the ``CatalogManifest`` that
``IndicatorCatalogRepository.sync`` consumes.

The registry also computes the deterministic manifest hash so sync
can short-circuit when no registry state has changed.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from ghsci._hashing import canonical_digest
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import (
    AssetInput,
    FeatureAttributeInput,
    FeatureInput,
    IndicatorResultInput,
    ObservationInput,
    ParameterInput,
)
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
    IndicatorDependencyRow,
    IndicatorInputRow,
    InputKind,
)


class IndicatorRegistryError(LookupError):
    """Lookup failure or duplicate registration."""

    code = "indicator_registry"


_INPUT_KIND_BY_TYPE: dict[type, InputKind] = {
    FeatureInput: "feature",
    FeatureAttributeInput: "feature_attribute",
    ObservationInput: "observation",
    IndicatorResultInput: "indicator_result",
    AssetInput: "asset",
    ParameterInput: "parameter",
}


def _input_kind_for(input_obj: Any) -> InputKind:
    """Map a typed input instance to its catalog ``input_kind``."""
    for cls, kind in _INPUT_KIND_BY_TYPE.items():
        if isinstance(input_obj, cls):
            return kind
    raise IndicatorRegistryError(f"unknown input type {type(input_obj).__name__}")


class IndicatorRegistry:
    """Indexed by ``slug``.

    Process-global by convention (the module-level
    ``indicator_registry`` instance is what ``@indicator`` writes
    to), but the class is plain so tests can construct an isolated
    registry without polluting global state.
    """

    def __init__(self) -> None:
        self._kernels: dict[str, Callable[..., Any]] = {}

    def register(self, fn: Callable[..., Any]) -> None:
        spec = getattr(fn, "__indicator_spec__", None)
        if not isinstance(spec, IndicatorSpec):
            raise IndicatorRegistryError(
                f"{getattr(fn, '__name__', fn)!r} has no __indicator_spec__; "
                "use @indicator to register"
            )
        if spec.slug in self._kernels and self._kernels[spec.slug] is not fn:
            raise IndicatorRegistryError(
                f"indicator already registered for slug={spec.slug!r}"
            )
        self._kernels[spec.slug] = fn

    def unregister(self, fn_or_slug: Callable[..., Any] | str) -> None:
        """Test-helper; not used in production code paths."""
        if callable(fn_or_slug):
            spec = getattr(fn_or_slug, "__indicator_spec__", None)
            if isinstance(spec, IndicatorSpec):
                self._kernels.pop(spec.slug, None)
        else:
            self._kernels.pop(fn_or_slug, None)

    def get(self, slug: str) -> Callable[..., Any]:
        try:
            return self._kernels[slug]
        except KeyError as exc:
            raise IndicatorRegistryError(
                f"no indicator registered for slug={slug!r}",
            ) from exc

    def get_spec(self, slug: str) -> IndicatorSpec:
        spec = self.get(slug).__indicator_spec__  # type: ignore[attr-defined]
        assert isinstance(spec, IndicatorSpec)
        return spec

    def all_specs(self) -> list[IndicatorSpec]:
        """Snapshot of every registered spec, slug-sorted."""
        return sorted(
            (
                fn.__indicator_spec__  # type: ignore[attr-defined]
                for fn in self._kernels.values()
            ),
            key=lambda s: s.slug,
        )

    def __contains__(self, slug: str) -> bool:
        return slug in self._kernels

    def __len__(self) -> int:
        return len(self._kernels)

    def clear(self) -> None:
        """Test-helper; never call from production code."""
        self._kernels.clear()

    # ---- Catalog projection -----------------------------------------

    def to_manifest(self) -> CatalogManifest:
        """Project the registry into the
        ``IndicatorCatalogRepository.sync`` shape.

        Builds:
          * one ``IndicatorDefinitionRow`` per registered indicator
          * one ``IndicatorInputRow`` per (slug, alias)
          * one ``IndicatorDependencyRow`` per
            ``IndicatorResultInput`` (derived; never authored
            directly)
          * a deterministic ``manifest_hash``
        """
        from ghsci.indicators.metrics import metric_publications

        metric_publications(self)  # Fail invalid family ownership before catalog I/O.
        now = datetime.now(UTC)
        defs: list[IndicatorDefinitionRow] = []
        inputs: list[IndicatorInputRow] = []
        deps: list[IndicatorDependencyRow] = []

        for spec in self.all_specs():
            spec_inputs: list[IndicatorInputRow] = []
            spec_deps: list[IndicatorDependencyRow] = []
            params_schema: dict[str, Any] = {}
            if spec.parameters_model is not None:
                params_schema = spec.parameters_model.model_json_schema()
            defs.append(
                IndicatorDefinitionRow(
                    slug=spec.slug,
                    name=spec.name,
                    description=spec.description,
                    category=spec.category,
                    version=spec.version,
                    status=spec.status,
                    computation_kind=spec.computation_kind,
                    implementation_ref=spec.implementation_ref,
                    result_grain=spec.result_grain,
                    applies_to=list(spec.applies_to),
                    value_type=spec.value_type,
                    unit=spec.unit,
                    valid_min=spec.valid_min,
                    valid_max=spec.valid_max,
                    aggregation_method=spec.aggregation_method,
                    parameters_json=params_schema,
                    materializations_json={"kinds": list(spec.materializations)},
                    metadata_json={},
                    synced_at=now,
                )
            )

            for alias, input_obj in sorted(spec.inputs.items()):
                kind = _input_kind_for(input_obj)
                # ``attribute_key`` is spelled the same on ObservationInput and
                # FeatureAttributeInput but means a different thing: a key in
                # curated.observation vs one in curated.feature.attributes_json. Route
                # it by kind — a blanket getattr would file every overlap fraction as
                # an observation key, and the catalog would then be quietly lying
                # about where to find it.
                attribute_key = getattr(input_obj, "attribute_key", None)
                is_feature_attribute = isinstance(input_obj, FeatureAttributeInput)
                # Each input has a base set of fields; extras are
                # discriminator-specific. Pull them by attribute.
                spec_inputs.append(
                    IndicatorInputRow(
                        indicator_slug=spec.slug,
                        input_alias=alias,
                        input_kind=kind,
                        required=input_obj.required,
                        feature_type_slug=getattr(input_obj, "feature_type_slug", None),
                        observation_attribute_key=(
                            None if is_feature_attribute else attribute_key
                        ),
                        feature_attribute_key=(
                            attribute_key if is_feature_attribute else None
                        ),
                        dependency_indicator_slug=getattr(
                            input_obj, "dependency_indicator_slug", None
                        ),
                        asset_role=getattr(input_obj, "asset_role", None),
                        cardinality=input_obj.cardinality,
                        filters_json=dict(input_obj.filters or {}),
                        metadata_json={
                            **(
                                {"grouped_by": input_obj.grouped_by}
                                if input_obj.grouped_by is not None
                                else {}
                            ),
                            **(
                                {"weight": getattr(input_obj, "weight", None)}
                                if isinstance(input_obj, IndicatorResultInput)
                                and input_obj.weight is not None
                                else {}
                            ),
                            **(
                                {
                                    "weight_multiplier_input": (
                                        input_obj.weight_multiplier_input
                                    )
                                }
                                if isinstance(input_obj, IndicatorResultInput)
                                and input_obj.weight_multiplier_input is not None
                                else {}
                            ),
                            **(
                                {"format": getattr(input_obj, "format", None)}
                                if isinstance(input_obj, AssetInput)
                                and input_obj.format is not None
                                else {}
                            ),
                            **(
                                {"parameter_key": input_obj.parameter_key}
                                if isinstance(input_obj, ParameterInput)
                                else {}
                            ),
                        },
                    )
                )
                if isinstance(input_obj, IndicatorResultInput):
                    spec_deps.append(
                        IndicatorDependencyRow(
                            indicator_slug=spec.slug,
                            depends_on_slug=input_obj.dependency_indicator_slug,
                            dependency_role=alias,
                            weight=input_obj.weight,
                            metadata_json={},
                        )
                    )
            inputs.extend(spec_inputs)
            deps.extend(spec_deps)

        manifest_hash = _compute_manifest_hash(defs, inputs, deps)
        return CatalogManifest(
            definitions=defs,
            inputs=inputs,
            dependencies=deps,
            manifest_hash=manifest_hash,
        )


def _compute_manifest_hash(
    defs: list[IndicatorDefinitionRow],
    inputs: list[IndicatorInputRow],
    deps: list[IndicatorDependencyRow],
) -> str:
    """Deterministic SHA-256 over canonicalized JSON.

    Per ``09_INDICATOR_LIFECYCLE.md`` "Manifest hash":
    1. Sorted list of indicator slugs.
    2. Per slug: the canonicalized JSON of definition columns
       (excluding ``synced_at``), then sorted inputs in canonical JSON.
    3. SHA-256.
    """
    payload: list[dict[str, Any]] = []
    inputs_by_slug: dict[str, list[IndicatorInputRow]] = {}
    for input_row in inputs:
        inputs_by_slug.setdefault(input_row.indicator_slug, []).append(input_row)
    deps_by_slug: dict[str, list[IndicatorDependencyRow]] = {}
    for dep_row in deps:
        deps_by_slug.setdefault(dep_row.indicator_slug, []).append(dep_row)

    for d in sorted(defs, key=lambda r: r.slug):
        d_dict = d.model_dump(mode="json", exclude={"synced_at"})
        slug_inputs = sorted(
            (i.model_dump(mode="json") for i in inputs_by_slug.get(d.slug, [])),
            key=lambda r: r["input_alias"],
        )
        slug_deps = sorted(
            (i.model_dump(mode="json") for i in deps_by_slug.get(d.slug, [])),
            key=lambda r: r["depends_on_slug"],
        )
        payload.append({"def": d_dict, "inputs": slug_inputs, "deps": slug_deps})

    return canonical_digest(payload)


# Process-global registry. ``@indicator`` writes to this; the
# planner / worker / catalog sync read from it.
indicator_registry: IndicatorRegistry = IndicatorRegistry()


__all__ = [
    "IndicatorRegistry",
    "IndicatorRegistryError",
    "indicator_registry",
]
