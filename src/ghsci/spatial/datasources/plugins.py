"""
Simple plugin system for datasources.

Allows users to register custom loaders for new file formats.
"""

import logging
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

# Global registry for custom loaders
_CUSTOM_LOADERS: Dict[str, Callable] = {}

def register_loader(name: str, loader_func: Callable) -> None:
    """
    Register a custom loader function.
    
    Args:
        name: Format name (e.g., 'gpx', 'kml', 'custom_format')
        loader_func: Function that takes (path: str, **kwargs) and returns data
        
    Examples:
        >>> def load_gpx(path: str, **kwargs):
        ...     import gpxpy
        ...     return gpxpy.parse(open(path))
        ...
        >>> register_loader('gpx', load_gpx)
    """
    if not callable(loader_func):
        raise TypeError(f"Loader {loader_func} must be callable")
    
    # Validate loader signature
    import inspect
    sig = inspect.signature(loader_func)
    params = list(sig.parameters.keys())
    
    valid_first_params = ['path', 'url', 'place']
    if len(params) < 1 or params[0] not in valid_first_params:
        raise ValueError(f"Loader {name} must have one of {valid_first_params} as first parameter")
    
    _CUSTOM_LOADERS[name] = loader_func
    logger.info(f"Registered custom loader: {name}")

def get_loader(name: str) -> Optional[Callable]:
    """
    Get a loader function by name.
    
    Args:
        name: Format name
        
    Returns:
        Loader function or None if not found
    """
    # Check custom loaders first
    if name in _CUSTOM_LOADERS:
        return _CUSTOM_LOADERS[name]
    
    # Check built-in loaders
    from .loaders import LOADERS
    return LOADERS.get(name)

def list_loaders() -> Dict[str, Callable]:
    """
    List all available loaders (built-in + custom).
    
    Returns:
        Dict mapping format names to loader functions
    """
    from .loaders import LOADERS
    
    # Combine built-in and custom loaders (custom take precedence)
    all_loaders = LOADERS.copy()
    all_loaders.update(_CUSTOM_LOADERS)
    return all_loaders

def unregister_loader(name: str) -> bool:
    """
    Unregister a custom loader.
    
    Args:
        name: Format name to unregister
        
    Returns:
        True if loader was unregistered, False if not found
    """
    if name in _CUSTOM_LOADERS:
        del _CUSTOM_LOADERS[name]
        logger.info(f"Unregistered custom loader: {name}")
        return True
    return False


 