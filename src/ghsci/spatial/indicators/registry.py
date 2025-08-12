"""Indicator registry."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from typing import Callable, Dict, List, Mapping, Optional, Any, Iterable
import json
import hashlib
from importlib import metadata

from .indicator import Indicator

logger = logging.getLogger(__name__)

# Global registry storage
_INDICATORS: Dict[str, IndicatorSpec] = {}


class IndicatorRegistrationError(Exception):
    """Raised when indicator registration fails."""
    
    def __init__(self, message: str, indicator_id: str = None):
        super().__init__(message)
        self.indicator_id = indicator_id


class IndicatorNotFoundError(Exception):
    """Raised when requested indicator is not found."""
    
    def __init__(self, message: str, indicator_id: str = None):
        super().__init__(message)
        self.indicator_id = indicator_id


@dataclass
class IndicatorMetadata:
    """Metadata for a spatial indicator."""
    id: str
    name: str
    description: str
    units: str
    version: str
    parameters: Dict[str, Any]
    layers: List[str] = field(default_factory=list)  


@dataclass
class IndicatorSpec:
    """A registered indicator with its metadata and compute function.
    
    Args:
        metadata: Indicator metadata
        compute_func: Function that computes the indicator values
    """
    metadata: IndicatorMetadata
    compute_func: Callable


def register_indicator(indicator: IndicatorSpec) -> None:
    """Register an indicator in the global registry.
    
    Args:
        indicator: The indicator to register
        
    Raises:
        IndicatorRegistrationError: If registration fails due to invalid metadata
    """
    if not indicator.metadata.id:
        raise IndicatorRegistrationError("Indicator ID cannot be empty", indicator.metadata.id)
    
    if not callable(indicator.compute_func):
        raise IndicatorRegistrationError("Compute function must be callable", indicator.metadata.id)
    
    if indicator.metadata.id in _INDICATORS:
        logger.warning(f"Overwriting existing indicator registration: {indicator.metadata.id}")
    
    _INDICATORS[indicator.metadata.id] = indicator


def list_indicators() -> List[Dict[str, str]]:
    """List all registered indicators with basic metadata."""
    return [
        {
            "id": indicator.metadata.id,
            "name": indicator.metadata.name,
            "description": indicator.metadata.description,
            "units": indicator.metadata.units,
            "version": indicator.metadata.version,
        }
        for indicator in _INDICATORS.values()
    ]


def export_catalog_schema() -> Dict[str, object]:
    """Export a consolidated JSON schema catalog for all indicators."""
    catalog: Dict[str, object] = {"indicators": {}}
    for indicator in _INDICATORS.values():
        catalog["indicators"][indicator.metadata.id] = {
            "name": indicator.metadata.name,
            "description": indicator.metadata.description,
            "version": indicator.metadata.version,
            "units": indicator.metadata.units,
            "layers": indicator.metadata.layers,
        }
    return catalog


def get_indicator(indicator_id: str) -> IndicatorSpec:
    """Get a registered indicator by ID.
    
    Args:
        indicator_id: The ID of the indicator to retrieve
        
    Returns:
        The registered indicator
        
    Raises:
        IndicatorNotFoundError: If indicator is not found
    """
    if indicator_id not in _INDICATORS:
        raise IndicatorNotFoundError(f"Indicator '{indicator_id}' not found. Available: {_INDICATORS.keys()}", indicator_id)
    return _INDICATORS[indicator_id]


def get_indicator_schema(indicator_id: str) -> Dict[str, Any]:
    """Get indicator schema for OpenAPI/JSON Schema compatibility.
    
    Args:
        indicator_id: ID of the indicator
        
    Returns:
        Dictionary with schema information
        
    Raises:
        IndicatorNotFoundError: If indicator is not found
    """
    indicator = get_indicator(indicator_id)
    
    schema = {
        "type": "object",
        "properties": {},
        "layers": indicator.metadata.layers,
        "title": indicator.metadata.name,
        "description": indicator.metadata.description,
        "units": indicator.metadata.units,
        "version": indicator.metadata.version,
    }
    
    # Add parameter properties
    # Type mapping for parameter schema generation
    type_mapping = {
        bool: "boolean",
        int: "number", 
        float: "number",
        str: "string"
    }
    
    for param_name, param_value in indicator.metadata.parameters.items():
        param_type = type_mapping.get(type(param_value), "string")
        default_value = param_value if param_type != "string" else str(param_value)
        
        schema["properties"][param_name] = {
            "type": param_type,
            "default": default_value,
        }
    
    return schema


def _get_settings_module() -> Optional[Any]:
    """Get the settings module if available.
    
    Returns:
        Settings module or None if not available
    """
    try:
        from ghsci.settings import settings
        return settings
    except ImportError:
        logger.debug("Settings module not available")
        return None
    except Exception as e:
        logger.warning(f"Error loading settings: {e}")
        return None


def _gather_shared_settings() -> Dict[str, object]:
    """Gather shared settings from configuration.
    
    Returns:
        Merged settings dictionary, empty if configuration unavailable
    """
    settings = _get_settings_module()
    if not settings:
        return {}

    merged: Dict[str, object] = {}
    for section_name in ("network", "grid", "population"):
        section = getattr(settings.user, section_name, None)
        if section is None:
            continue
        if isinstance(section, dict):
            merged.update(section)
        else:
            # typed model
            try:
                merged.update(section.model_dump())  # type: ignore[attr-defined]
            except AttributeError as e:
                logger.debug(f"Section '{section_name}' has no model_dump method: {e}")
            except Exception as e:
                logger.warning(f"Failed to extract settings from section '{section_name}': {e}")
    return merged


def _get_per_indicator_overrides(indicator_id: str) -> Dict[str, object]:
    """Get per-indicator overrides from configuration.
    
    Args:
        indicator_id: ID of the indicator to get overrides for
        
    Returns:
        Override parameters dictionary
    """
    settings = _get_settings_module()
    if not settings:
        return {}
    
    overrides = getattr(settings.user, "indicators", {}) or {}
    return overrides.get(indicator_id, {})


def clear_registry() -> None:
    """Clear all registered indicators. Useful for testing."""
    global _INDICATORS
    _INDICATORS.clear()
    logger.debug("Indicator registry cleared")


def is_registered(indicator_id: str) -> bool:
    """Check if an indicator is registered.
    
    Args:
        indicator_id: ID of the indicator to check
        
    Returns:
        True if indicator is registered, False otherwise
    """
    return indicator_id in _INDICATORS


def unregister_indicator(indicator_id: str) -> bool:
    """Unregister an indicator from the registry.
    
    Args:
        indicator_id: ID of the indicator to unregister
        
    Returns:
        True if indicator was found and removed, False otherwise
    """
    if indicator_id in _INDICATORS:
        del _INDICATORS[indicator_id]
        logger.info(f"Unregistered indicator: {indicator_id}")
        return True
    return False


def resolve_parameters(indicator_id: str, overrides: Optional[Mapping[str, object]] = None) -> Dict[str, object]:
    """Resolve parameters with precedence: defaults < shared < per-indicator < runtime overrides.
    
    Args:
        indicator_id: ID of the indicator
        overrides: Runtime parameter overrides
        
    Returns:
        Resolved parameters dictionary
        
    Raises:
        IndicatorNotFoundError: If indicator is not found
        ValueError: If parameter validation fails
    """
    indicator = get_indicator(indicator_id)
    defaults = indicator.metadata.parameters
    shared = _gather_shared_settings()
    # Map global grid.compute_crs to per-indicator processing_crs if not explicitly provided
    if 'compute_crs' in shared and 'processing_crs' not in defaults and (not overrides or 'processing_crs' not in overrides):
        shared['processing_crs'] = shared.pop('compute_crs')
    per_indicator = _get_per_indicator_overrides(indicator_id)
    result: Dict[str, object] = {**defaults, **shared, **per_indicator}
    if overrides:
        result.update(overrides)
    
    return result


def instantiate_indicator(indicator_id: str, overrides: Optional[Mapping[str, object]] = None) -> Indicator:
    """Instantiate an indicator with resolved parameters."""
    indicator = get_indicator(indicator_id)
    effective_params = resolve_parameters(indicator_id, overrides)
    
    return Indicator(
        name=indicator.metadata.id,
        compute_func=indicator.compute_func,
        description=indicator.metadata.description,
        units=indicator.metadata.units,
        parameters=effective_params,
        layers=indicator.metadata.layers,
    )


def parameters_hash(parameters: Mapping[str, object]) -> str:
    """Stable hash for parameters for use in filenames/caches."""
    blob = json.dumps(parameters, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def discover_indicators() -> int:
    """Load external indicators via entry points (group: 'ghsci.indicators').
    
    Returns:
        Number of successfully loaded indicator modules
    """
    count = 0
    try:
        eps = metadata.entry_points().select(group="ghsci.indicators")
    except Exception as e:
        logger.error(f"Failed to discover entry points: {e}")
        return 0
    
    for ep in eps:
        try:
            obj = ep.load()
            res = obj()
            if isinstance(res, list):
                for indicator in res:
                    register_indicator(indicator)
                    count += 1
            else:
                logger.warning(f"Entry point {ep.name} did not return a list of indicators")
        except Exception as e:
            logger.error(f"Failed to load indicator from entry point {ep.name}: {e}")
            continue
    
    logger.info(f"Discovered {count} external indicators")
    return count


def get_registry_stats() -> Dict[str, Any]:
    """Get statistics about the current registry state.
    
    Returns:
        Dictionary with registry statistics
    """
    unique_layers = {layer for ind in _INDICATORS.values() for layer in (ind.metadata.layers or [])}
    return {
        "n_indicators": len(_INDICATORS),
        "n_indicators_by_version": _count_by_field(_INDICATORS.values(), lambda i: i.metadata.version),
        "n_indicators_with_layers": sum(1 for i in _INDICATORS.values() if i.metadata.layers),
        "n_layers": len(unique_layers),
    }


def _count_by_field(indicators: Iterable[IndicatorSpec], field_getter: Callable) -> Dict[str, int]:
    """Helper to count indicators by a field value."""
    counts: Dict[str, int] = {}
    for indicator in indicators:
        value = field_getter(indicator)
        counts[value] = counts.get(value, 0) + 1
    return counts


def indicator(
    *,
    id: str,
    name: str,
    units: str,
    description: str = "",
    version: str = "1.0.0",
    defaults: Mapping[str, Any] = None,
    layers: Optional[List[str]] = None,
):
    """Simplified decorator to register a function as an indicator.
    
    Args:
        id: Unique identifier for the indicator
        name: Human-readable name
        units: Units of measurement
            description: Detailed description
    version: Version string
    defaults: Default parameter values
    layers: Required input layers
        
    Returns:
        Decorator function
        
    Raises:
        IndicatorRegistrationError: If registration parameters are invalid
        
    Example:
        @indicator(
            id="population_density",
            name="Population Density",
            units="people/km²",
            description="Population per unit area",
            defaults={"grid_size": 1000},
            layers=["population", "area"]
        )
        def compute_population_density(layers, grid_size=1000, **kwargs):
            return layers["population"] / layers["area"] * grid_size
    """
    if not id or not isinstance(id, str):
        raise IndicatorRegistrationError("Indicator ID must be a non-empty string", id)
    
    if not name or not isinstance(name, str):
        raise IndicatorRegistrationError("Indicator name must be a non-empty string", id)
    
    if not units or not isinstance(units, str):
        raise IndicatorRegistrationError("Indicator units must be a non-empty string", id)
    
    defaults = defaults or {}

    def _decorator(func: Callable):
        metadata_obj = IndicatorMetadata(
            id=id,
            name=name,
            description=description,
            units=units,
            version=version,
            parameters=defaults,
            layers=layers or [],
        )
        
        registered_indicator = IndicatorSpec(
            metadata=metadata_obj,
            compute_func=func
        )
        
        register_indicator(registered_indicator)
        return func

    return _decorator
