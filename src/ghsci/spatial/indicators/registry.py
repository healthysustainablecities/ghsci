"""
Indicator registry system.

This module provides the core indicator registration functionality using a decorator-based
pattern. Indicators are registered via the @indicator decorator and can be retrieved
using the provided query functions.

Layer loading functionality has been moved to loaders.py.
"""

from __future__ import annotations

import logging
from graphlib import CycleError, TopologicalSorter
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Set, Tuple

from ghsci.api.models import DataType, IndicatorSchema, LayerSpec
from ghsci.spatial.indicators.exceptions import IndicatorNotFoundError

logger = logging.getLogger(__name__)

# ============================================================================
# INDICATOR REGISTRATION SYSTEM
# ============================================================================

_INDICATORS: Dict[str, Tuple[IndicatorSchema, Callable]] = {}


class IndicatorFunction(Protocol):
    """Protocol for indicator implementation functions.

    Implementations are invoked with a layers dict and parameter kwargs validated
    against the indicator's schema.
    """

    def __call__(self, layers: Dict[str, Any], **kwargs: Any) -> Any:
        ...


def indicator(
    *,
    id: str,
    name: str,
    description: str,
    input_layers: Dict[str, "LayerSpec"],
    parameters: Dict[str, Any],
    output_type: "DataType",
    output_format: str,
    version: str = "1.0.0",
    category: Optional[str] = None,
    tags: Optional[List[str]] = None,
    prerequisites: Optional[List[str]] = None,
) -> Callable:
    """Decorator to register an indicator function with its schema.

    Args:
        id: Unique identifier for the indicator
        name: Human-readable name
        description: Description of what the indicator calculates
        input_layers: Dictionary of required input layers
        parameters: Dictionary of configurable parameters
        output_type: Type of output data (raster, vector, etc.)
        output_format: Format of the output file
        version: Version of the indicator (default: "1.0.0")
        category: Category path for hierarchical organization (e.g., "Demographics/Population")
        tags: List of tags for additional categorization

    Returns:
        Decorator function that registers the indicator

    Example:
        @indicator(
            id="my_indicator",
            name="My Custom Indicator",
            description="Calculates something interesting",
            input_layers={"layer1": LayerSpec(...)},
            parameters={"param1": ParameterSchema(...)},
            output_type=DataType.RASTER,
            output_format="tif"
        )
        def calculate_my_indicator(layers, **kwargs):
            # Implementation
            pass
    """

    def _decorator(func: Callable) -> Callable:
        if id in _INDICATORS:
            logger.warning(
                f"Indicator '{id}' is being re-registered. Previous registration will be overwritten."
            )

        schema = IndicatorSchema(
            id=id,
            name=name,
            description=description,
            input_layers=input_layers,
            parameters=parameters,
            output_type=output_type,
            output_format=output_format,
            version=version,
            category=category,
            tags=tags,
            prerequisites=prerequisites,
        )
        _INDICATORS[id] = (schema, func)
        return func

    return _decorator


def get_indicator_schema(indicator_id: str) -> "IndicatorSchema":
    """Retrieve the schema for a registered indicator.

    Args:
        indicator_id: The unique identifier of the indicator

    Returns:
        IndicatorSchema for the requested indicator

    Raises:
        IndicatorNotFoundError: If the indicator is not registered
    """
    entry = _get_indicator_entry(indicator_id)
    return entry[0]


def list_indicators() -> Dict[str, "IndicatorSchema"]:
    """Get all registered indicators.

    Returns:
        Dictionary mapping indicator IDs to their schemas
    """
    return {indicator_id: entry[0] for indicator_id, entry in _INDICATORS.items()}


def get_indicator_function(indicator_id: str) -> Callable:
    """Retrieve the implementation function for a registered indicator.

    Args:
        indicator_id: The unique identifier of the indicator

    Returns:
        The indicator's implementation function

    Raises:
        IndicatorNotFoundError: If the indicator is not registered
    """
    entry = _get_indicator_entry(indicator_id)
    return entry[1]


def unregister_indicator(indicator_id: str) -> None:
    """Remove an indicator from the registry.

    Useful for testing or dynamic plugin systems.

    Args:
        indicator_id: The unique identifier of the indicator to remove

    Raises:
        IndicatorNotFoundError: If the indicator is not registered
    """
    if indicator_id not in _INDICATORS:
        raise IndicatorNotFoundError(
            f"Cannot unregister indicator '{indicator_id}': not found in registry",
            indicator_id=indicator_id,
        )
    del _INDICATORS[indicator_id]
    logger.info(f"Unregistered indicator: {indicator_id}")


def get_all_indicators() -> Dict[str, Tuple[IndicatorSchema, Callable]]:
    """Return a shallow copy of all registered indicators."""
    return _INDICATORS.copy()


def _get_indicator_entry(indicator_id: str) -> Tuple[IndicatorSchema, Callable]:
    """Internal helper to fetch an indicator entry or raise a consistent error."""
    if indicator_id not in _INDICATORS:
        available = ", ".join(_INDICATORS.keys())
        raise IndicatorNotFoundError(
            f"Indicator '{indicator_id}' not found in registry. Available: {available}",
            indicator_id=indicator_id,
        )
    return _INDICATORS[indicator_id]


def clear_indicators() -> None:
    """Clear all registered indicators.

    Useful for testing or reloading indicators.
    """
    _INDICATORS.clear()
    logger.info("Cleared all registered indicators")


def validate_indicator_parameters(
    indicator_id: str,
    parameters: Optional[Mapping[str, Any]],
    *,
    schema: Optional[IndicatorSchema] = None,
) -> Dict[str, Any]:
    """Validate and normalize indicator parameters against the registered schema.

    This keeps the indicator function interface flexible (`**kwargs`) while ensuring:
    - Unknown parameters are rejected
    - Required parameters are enforced
    - Defaults are applied
    - Basic type coercion is applied for number/string/boolean types
    """
    if schema is None:
        schema = get_indicator_schema(indicator_id)

    params_in: Dict[str, Any] = dict(parameters or {})
    schema_params = schema.parameters or {}

    if not schema_params:
        if params_in:
            raise ValueError(
                f"Indicator '{indicator_id}' accepts no parameters, but received: {list(params_in.keys())}"
            )
        return {}

    unknown = set(params_in.keys()) - set(schema_params.keys())
    if unknown:
        raise ValueError(
            f"Indicator '{indicator_id}' received unknown parameters: {sorted(unknown)}. "
            f"Expected: {sorted(schema_params.keys())}. "
            f"Received: {sorted(params_in.keys())}."
        )

    validated: Dict[str, Any] = {}

    for name, ps in schema_params.items():
        required = bool(getattr(ps, "required", False))
        default = getattr(ps, "default", None)
        expected_type = getattr(ps, "type", None)

        if name in params_in:
            value = params_in[name]
            if value is None:
                if required:
                    raise ValueError(
                        f"Indicator '{indicator_id}' requires parameter '{name}', got None"
                    )
                validated[name] = None
                continue

            if expected_type == "number":
                # bool is a subclass of int; reject it for numeric params
                if isinstance(value, bool):
                    raise ValueError(
                        f"Indicator '{indicator_id}' parameter '{name}' must be a number, got bool"
                    )
                if not isinstance(value, (int, float)):
                    try:
                        value = float(value)
                    except (TypeError, ValueError) as e:
                        raise ValueError(
                            f"Indicator '{indicator_id}' parameter '{name}' must be a number, got {type(value).__name__}: {value!r}"
                        ) from e
            elif expected_type == "string":
                if not isinstance(value, str):
                    value = str(value)
            elif expected_type == "boolean":
                if not isinstance(value, bool):
                    if isinstance(value, str):
                        value = value.strip().lower() in ("true", "1", "yes", "on")
                    else:
                        value = bool(value)

            validated[name] = value
            continue

        if default is not None:
            validated[name] = default
            continue

        if required:
            raise ValueError(f"Indicator '{indicator_id}' requires parameter '{name}'")

    return validated


def resolve_indicator_order(indicator_ids: List[str]) -> List[str]:
    """Topologically sort requested indicators plus their prerequisites.

    Uses Python standard library `graphlib.TopologicalSorter` (Python 3.9+).
    """
    sorter: TopologicalSorter[str] = TopologicalSorter()
    visited: Set[str] = set()

    def add_with_deps(iid: str) -> None:
        if iid in visited:
            return
        visited.add(iid)
        schema = get_indicator_schema(iid)  # raises if unknown
        deps = list(schema.prerequisites or [])
        for dep in deps:
            # validate dep exists
            get_indicator_schema(dep)
            add_with_deps(dep)
        sorter.add(iid, *deps)

    for iid in indicator_ids:
        add_with_deps(iid)

    try:
        return list(sorter.static_order())
    except CycleError as e:
        # CycleError args format: ('nodes are in a cycle', ['a','b','a'])
        cycle = None
        if len(getattr(e, "args", ())) > 1:
            cycle = e.args[1]
        if cycle:
            raise ValueError(
                f"Cycle detected in indicator prerequisites: {' -> '.join(map(str, cycle))}"
            ) from e
        raise ValueError("Cycle detected in indicator prerequisites") from e


def compute_indicators_with_dependencies(
    indicator_ids: List[str],
    base_layers: Dict[str, Any],
    overrides: Optional[Dict[str, Mapping[str, object]]] = None,
) -> Dict[str, Any]:
    """Compute indicators honoring prerequisites; shared prerequisites run once."""
    overrides = overrides or {}
    order = resolve_indicator_order(indicator_ids)
    computed: Dict[str, Any] = {}

    if "_computed" in base_layers:
        raise ValueError(
            "Reserved key '_computed' found in base_layers; please rename it."
        )

    for iid in order:
        schema = get_indicator_schema(iid)
        # Validate prerequisites have been computed before executing this indicator
        prereqs = list(schema.prerequisites or [])
        if prereqs:
            missing = [p for p in prereqs if p not in computed]
            if missing:
                raise RuntimeError(
                    f"Indicator '{iid}' requires prerequisite(s) {missing} but they are missing from _computed. "
                    f"Computed so far: {list(computed.keys())}"
                )

        params = validate_indicator_parameters(
            iid, overrides.get(iid, {}), schema=schema
        )
        func = get_indicator_function(iid)
        layers = dict(base_layers)
        layers["_computed"] = computed
        result = func(layers, **params)
        computed[iid] = result

    return {iid: computed[iid] for iid in indicator_ids}
