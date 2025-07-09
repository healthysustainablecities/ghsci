# factory.py

from typing import Dict, Any, Optional, Type
from .source.base import DataSource, DATASOURCE_REGISTRY
from .backend.base import Backend, BACKEND_REGISTRY

def make_datasource(cfg: Dict[str, Any]) -> DataSource:
    """
    Create a data source with appropriate backend based on configuration.
    
    Args:
        cfg: Configuration dictionary with the following keys:
            - kind: Type of data source (must be in DATASOURCE_REGISTRY)
            - backend: Type of backend (must be in BACKEND_REGISTRY)
            - Additional backend-specific parameters
            
    Returns:
        Configured DataSource instance with attached backend
        
    Raises:
        ValueError: If kind or backend is unknown or required parameters are missing
    """
    # Validate required configuration parameters
    if 'kind' not in cfg:
        raise ValueError("Missing 'kind' in datasource configuration")
    if 'backend' not in cfg:
        raise ValueError("Missing 'backend' in datasource configuration")
    
    ds_cls = DATASOURCE_REGISTRY.get(cfg['kind'])
    bk_cls = BACKEND_REGISTRY.get(cfg['backend'])
    
    if not ds_cls:
        available = ", ".join(DATASOURCE_REGISTRY.keys())
        raise ValueError(f"Unknown source kind: {cfg['kind']}. Available: {available}")
    if not bk_cls:
        available = ", ".join(BACKEND_REGISTRY.keys())
        raise ValueError(f"Unknown backend: {cfg['backend']}. Available: {available}")

    # Extract only the parameters needed for backend initialization
    bk_args = {k: cfg[k] for k in bk_cls.__init__.__code__.co_varnames 
               if k in cfg and k != 'self'}
    
    try:
        backend = bk_cls(**bk_args)
    except TypeError as e:
        raise ValueError(f"Backend initialization error: {str(e)}")
    
    return ds_cls(backend, cfg)