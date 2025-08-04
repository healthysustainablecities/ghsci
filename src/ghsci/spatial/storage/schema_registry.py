from typing import Dict, Callable, Optional, List
import logging

logger = logging.getLogger(__name__)

# Simple registry of schema definitions
_SCHEMA_DEFINITIONS = {}
_initialized_schemas = {}  # Track per connection

def register_schema(name: str):
    """Decorator to register a schema definition function."""
    def decorator(func):
        _SCHEMA_DEFINITIONS[name] = func
        return func
    return decorator

def ensure_schema(connection, schema_name: str) -> bool:
    """Ensure a schema exists, initializing it if needed."""
    # Create a unique key for this connection
    conn_id = id(connection)
    
    if conn_id not in _initialized_schemas:
        _initialized_schemas[conn_id] = set()
    
    if schema_name in _initialized_schemas[conn_id]:
        return True
    
    if schema_name not in _SCHEMA_DEFINITIONS:
        logger.warning(f"No schema definition found for '{schema_name}'")
        return False
        
    try:
        _SCHEMA_DEFINITIONS[schema_name](connection)
        _initialized_schemas[conn_id].add(schema_name)
        return True
    except Exception as e:
        logger.error(f"Failed to initialize schema '{schema_name}': {e}")
        return False

def initialize_all_schemas(connection) -> List[str]:
    """Initialize all registered schemas."""
    success = []
    for name in _SCHEMA_DEFINITIONS:
        if ensure_schema(connection, name):
            success.append(name)
    return success
