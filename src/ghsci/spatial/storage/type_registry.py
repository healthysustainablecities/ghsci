"""
Type registry for data storage backends.

Provides a registry of data type handlers for storage backends.
"""

from typing import Any, Dict, Optional, List, Type, Callable
import pandas as pd
import geopandas as gpd
import logging

# Optional PyArrow import
try:
    import pyarrow as pa
    PYARROW_AVAILABLE = True
except ImportError:
    PYARROW_AVAILABLE = False

logger = logging.getLogger(__name__)

class TypeHandler:
    """Base class for data type handlers."""
    
    @classmethod
    def detect(cls, data: Any) -> bool:
        """Detect if data matches this type."""
        return False
    
    @classmethod
    def extract_metadata(cls, data: Any) -> Dict[str, Any]:
        """Extract metadata from data."""
        return {}
    
    @classmethod
    def prepare_for_storage(cls, data: Any) -> Any:
        """Prepare data for storage."""
        return data
    
    @classmethod
    def restore_from_storage(cls, data: Any, metadata: Dict[str, Any]) -> Any:
        """Restore data from storage."""
        return data


class DataFrameHandler(TypeHandler):
    """Handler for pandas DataFrames."""
    
    @classmethod
    def detect(cls, data: Any) -> bool:
        """Detect if data is a DataFrame."""
        return isinstance(data, pd.DataFrame) and not isinstance(data, gpd.GeoDataFrame)
    
    @classmethod
    def extract_metadata(cls, data: Any) -> Dict[str, Any]:
        """Extract metadata from DataFrame."""
        return {
            "dtypes": {col: str(dtype) for col, dtype in data.dtypes.items()},
            "index_name": data.index.name
        }
    
    @classmethod
    def prepare_for_storage(cls, data: Any) -> Any:
        """Prepare DataFrame for storage."""
        # Reset index if it has a name (to store the index as a column)
        if data.index.name is not None:
            return data.reset_index()
        return data
    
    @classmethod
    def restore_from_storage(cls, data: Any, metadata: Dict[str, Any]) -> Any:
        """Restore DataFrame from storage."""
        # Set index if it was stored as a column
        index_name = metadata.get("index_name")
        if index_name and index_name in data.columns:
            return data.set_index(index_name)
        return data


class GeoDataFrameHandler(TypeHandler):
    """Handler for GeoDataFrames with enhanced spatial support."""
    
    @classmethod
    def detect(cls, data: Any) -> bool:
        """Detect if data is a GeoDataFrame."""
        return isinstance(data, gpd.GeoDataFrame)
    
    @classmethod
    def extract_metadata(cls, data: Any) -> Dict[str, Any]:
        """Extract comprehensive metadata from GeoDataFrame."""
        spatial_metadata = cls._extract_spatial_metadata(data)
        
        return {
            "dtypes": {col: str(dtype) for col, dtype in data.dtypes.items()},
            "index_name": data.index.name,
            "crs": str(data.crs) if data.crs else None,
            "geometry_column": data.geometry.name,
            "spatial_metadata": spatial_metadata
        }
    
    @classmethod
    def prepare_for_storage(cls, data: Any) -> Dict[str, Any]:
        """Prepare GeoDataFrame for storage with spatial metadata."""
        # Make a copy to avoid modifying the original
        df_copy = data.copy()
        geometry_column = df_copy.geometry.name
        
        # Convert geometry to WKB for storage
        geometry_wkb = df_copy[geometry_column].apply(
            lambda x: x.wkb if x is not None and hasattr(x, 'wkb') else None
        )
        
        # Replace geometry column with WKB
        df_copy = df_copy.drop(columns=[geometry_column])
        df_copy[f"{geometry_column}_wkb"] = geometry_wkb
        
        # Reset index if it has a name
        if df_copy.index.name is not None:
            df_copy = df_copy.reset_index()
        
        # Extract spatial metadata
        spatial_metadata = cls._extract_spatial_metadata(data)
        
        return {
            'data': df_copy,
            'spatial_metadata': {
                'geometry_column': geometry_column,
                'original_crs': str(data.crs) if data.crs else None,
                'geometry_type': spatial_metadata.get('geometry_type'),
                'has_z_dimension': spatial_metadata.get('has_z_dimension', False),
                'bbox': spatial_metadata.get('bbox'),
                'total_features': len(data),
                'null_geometries': data[geometry_column].isnull().sum(),
                'valid_geometries': spatial_metadata.get('valid_geometries', 0)
            }
        }
    
    @classmethod
    def _extract_spatial_metadata(cls, data: Any) -> Dict[str, Any]:
        """Extract detailed spatial metadata from GeoDataFrame."""
        geometry_column = data.geometry.name
        non_null_geoms = data[geometry_column].dropna()
        
        if len(non_null_geoms) == 0:
            return {
                'geometry_type': 'EMPTY',
                'has_z_dimension': False,
                'bbox': None,
                'valid_geometries': 0
            }
        
        # Detect predominant geometry type
        geom_types = non_null_geoms.apply(lambda x: x.geom_type if x else None)
        geometry_type = geom_types.mode().iloc[0] if len(geom_types.mode()) > 0 else 'UNKNOWN'
        
        # Check for Z dimension
        has_z_dimension = any(hasattr(geom, 'has_z') and geom.has_z for geom in non_null_geoms.iloc[:100])
        
        # Calculate bounding box
        bbox = None
        try:
            bounds = data.total_bounds
            if not any(pd.isna(bounds)):
                bbox = {
                    'minx': float(bounds[0]),
                    'miny': float(bounds[1]), 
                    'maxx': float(bounds[2]),
                    'maxy': float(bounds[3])
                }
        except Exception:
            pass
        
        # Count valid geometries (sample for performance)
        sample_size = min(1000, len(non_null_geoms))
        sample_geoms = non_null_geoms.sample(n=sample_size) if len(non_null_geoms) > sample_size else non_null_geoms
        valid_sample = sum(1 for geom in sample_geoms if geom and geom.is_valid)
        valid_geometries = int((valid_sample / sample_size) * len(non_null_geoms)) if sample_size > 0 else 0
        
        return {
            'geometry_type': geometry_type,
            'has_z_dimension': has_z_dimension,
            'bbox': bbox,
            'valid_geometries': valid_geometries
        }
    
    @classmethod
    def restore_from_storage(cls, data: Any, metadata: Dict[str, Any]) -> Any:
        """Restore GeoDataFrame from storage with enhanced spatial support."""
        from shapely.wkb import loads as from_wkb
        
        # Get geometry column name from metadata
        geometry_column = metadata.get("geometry_column", "geometry")
        spatial_metadata = metadata.get("spatial_metadata", {})
        
        # Check for WKB column (new format) or geometry column (old format)
        wkb_column = f"{geometry_column}_wkb"
        
        if wkb_column in data.columns:
            # New format: use WKB column
            def safe_from_wkb(x):
                try:
                    if pd.notna(x):
                        # Handle different WKB formats
                        if isinstance(x, bytearray):
                            x = bytes(x)
                        elif isinstance(x, str):
                            # Handle hex-encoded WKB
                            x = bytes.fromhex(x)
                        return from_wkb(x)
                    return None
                except Exception:
                    return None
            
            # Create geometry column from WKB
            data[geometry_column] = data[wkb_column].map(safe_from_wkb)
            # Drop the WKB column
            data = data.drop(columns=[wkb_column])
            
        elif geometry_column in data.columns:
            # Old format: geometry column already exists
            def safe_from_wkb(x):
                try:
                    if pd.notna(x):
                        # Handle different WKB formats
                        if isinstance(x, bytearray):
                            x = bytes(x)
                        elif isinstance(x, str):
                            # Handle hex-encoded WKB
                            x = bytes.fromhex(x)
                        return from_wkb(x)
                    return None
                except Exception:
                    return None
            
            data[geometry_column] = data[geometry_column].map(safe_from_wkb)
        
        # Create GeoDataFrame
        gdf = gpd.GeoDataFrame(data, geometry=geometry_column)
        
        # Set CRS if it was stored
        crs = metadata.get("crs") or spatial_metadata.get("original_crs")
        if crs and crs != 'None':
            try:
                gdf.set_crs(crs, inplace=True)
            except Exception as e:
                logger.warning(f"Failed to set CRS {crs}: {e}")
            
        # Set index if it was stored as a column
        index_name = metadata.get("index_name")
        if index_name and index_name in gdf.columns:
            gdf.set_index(index_name, inplace=True)
            
        return gdf


class PyArrowTableHandler(TypeHandler):
    """Handler for PyArrow Tables with enhanced performance."""
    
    @classmethod
    def detect(cls, data: Any) -> bool:
        """Detect if data is a PyArrow Table."""
        if not PYARROW_AVAILABLE:
            return False
        return isinstance(data, pa.Table)
    
    @classmethod
    def extract_metadata(cls, data: Any) -> Dict[str, Any]:
        """Extract metadata from PyArrow Table."""
        if not PYARROW_AVAILABLE:
            raise RuntimeError("PyArrow is not available")
            
        # Get schema information
        schema_dict = {}
        for i, field in enumerate(data.schema):
            schema_dict[field.name] = {
                'type': str(field.type),
                'nullable': field.nullable,
                'metadata': dict(field.metadata) if field.metadata else {}
            }
        
        return {
            "schema": schema_dict,
            "num_rows": len(data),
            "num_columns": len(data.schema),
            "column_names": data.column_names,
            "pyarrow_schema": data.schema.to_string()
        }
    
    @classmethod
    def prepare_for_storage(cls, data: Any) -> Any:
        """Prepare PyArrow Table for storage - return as-is for zero-copy DuckDB integration."""
        if not PYARROW_AVAILABLE:
            raise RuntimeError("PyArrow is not available")
        
        # DuckDB can directly consume PyArrow Tables with zero-copy
        # No conversion needed - this is much faster than pandas roundtrip
        return data
    
    @classmethod
    def restore_from_storage(cls, data: Any, metadata: Dict[str, Any]) -> Any:
        """Restore PyArrow Table from storage with schema preservation."""
        if not PYARROW_AVAILABLE:
            logger.warning("PyArrow not available, returning as DataFrame")
            return data
        
        # If data is already a PyArrow Table (from DuckDB's fetch_arrow_table), 
        # we can return it directly or apply schema corrections
        if isinstance(data, pa.Table):
            try:
                # Check if we need to apply schema corrections from metadata
                original_schema = metadata.get("schema", {})
                
                if original_schema and cls._schemas_differ(data.schema, original_schema):
                    # Apply schema corrections if needed
                    return cls._apply_schema_corrections(data, original_schema)
                else:
                    # Schema is fine, return as-is (zero-copy!)
                    return data
                    
            except Exception as e:
                logger.debug(f"Schema correction failed: {e}")
                return data  # Return original table
        
        # If data is a pandas DataFrame, convert to PyArrow Table
        try:
            # Try to reconstruct the original PyArrow schema from metadata
            original_schema = metadata.get("schema", {})
            
            if original_schema:
                # Build PyArrow schema from stored metadata
                fields = []
                for col_name in data.columns:
                    if col_name in original_schema:
                        col_info = original_schema[col_name]
                        try:
                            # Parse the original PyArrow type
                            arrow_type = cls._parse_arrow_type(col_info.get('type', 'string'))
                            nullable = col_info.get('nullable', True)
                            field_metadata = col_info.get('metadata', {})
                            
                            field = pa.field(
                                col_name, 
                                arrow_type, 
                                nullable=nullable,
                                metadata=field_metadata if field_metadata else None
                            )
                            fields.append(field)
                        except Exception as e:
                            logger.debug(f"Failed to parse type for {col_name}: {e}")
                            # Fallback to inferred type
                            fields.append(pa.field(col_name, pa.string(), nullable=True))
                    else:
                        # New column not in original schema
                        fields.append(pa.field(col_name, pa.string(), nullable=True))
                
                if fields:
                    target_schema = pa.schema(fields)
                    return pa.Table.from_pandas(data, schema=target_schema, preserve_index=False)
            
            # Fallback: let PyArrow infer the schema from pandas dtypes
            return pa.Table.from_pandas(data, preserve_index=False)
            
        except Exception as e:
            logger.warning(f"Failed to restore as PyArrow table: {e}")
            # Return as DataFrame if PyArrow conversion fails
            return data
    
    @classmethod
    def _schemas_differ(cls, current_schema: pa.Schema, original_schema: Dict[str, Any]) -> bool:
        """Check if the current schema differs significantly from the original."""
        # Simple check: compare field names and types
        current_fields = {field.name: str(field.type) for field in current_schema}
        
        for col_name, col_info in original_schema.items():
            if col_name not in current_fields:
                return True
            if current_fields[col_name] != col_info.get('type', 'string'):
                return True
        
        return False
    
    @classmethod
    def _apply_schema_corrections(cls, table: pa.Table, original_schema: Dict[str, Any]) -> pa.Table:
        """Apply schema corrections to a PyArrow table."""
        # For now, return the table as-is
        # In the future, this could cast columns to their original types
        logger.debug("Schema corrections not yet implemented, returning table as-is")
        return table
    
    @classmethod
    def _parse_arrow_type(cls, type_string: str) -> pa.DataType:
        """Parse PyArrow type from string representation."""
        # Map common types
        type_mapping = {
            'int64': pa.int64(),
            'int32': pa.int32(),
            'float64': pa.float64(),
            'float32': pa.float32(),
            'string': pa.string(),
            'bool': pa.bool_(),
            'timestamp[ns]': pa.timestamp('ns'),
            'date32': pa.date32(),
            'binary': pa.binary()
        }
        
        # Handle more complex types
        if type_string.startswith('list<'):
            # Simple list type parsing
            return pa.list_(pa.string())  # Default to list of strings
        elif type_string.startswith('struct<'):
            # Default to string for complex structs
            return pa.string()
        
        return type_mapping.get(type_string, pa.string())


class TypeHandlerRegistry:
    """Registry for managing pluggable type handlers."""
    
    def __init__(self):
        """Initialize the registry with built-in handlers."""
        self._handlers: Dict[str, Type[TypeHandler]] = {
            "dataframe": DataFrameHandler,
            "geodataframe": GeoDataFrameHandler,
            "pyarrow_table": PyArrowTableHandler,
        }
        self._detectors: List[Tuple[str, Type[TypeHandler]]] = []
        self._update_detectors()
    
    def register_handler(self, type_name: str, handler: Type[TypeHandler]) -> None:
        """Register a type handler."""
        if not issubclass(handler, TypeHandler):
            raise TypeError(f"Handler must be a subclass of TypeHandler")
        self._handlers[type_name] = handler
        self._update_detectors()
    
    def unregister_handler(self, type_name: str) -> None:
        """Unregister a type handler."""
        if type_name in self._handlers:
            del self._handlers[type_name]
            self._update_detectors()
    
    def get_handler(self, type_name: str) -> Optional[Type[TypeHandler]]:
        """Get handler for a type."""
        return self._handlers.get(type_name)
    
    def detect_type(self, data: Any) -> str:
        """Detect type of data using registered handlers."""
        # Check custom detectors first (in registration order)
        for type_name, handler in self._detectors:
            try:
                if handler.detect(data):
                    return type_name
            except Exception as e:
                logger.debug(f"Detector {type_name} failed: {e}")
        
        # Fallback to basic type detection
        if isinstance(data, pd.DataFrame):
            return "dataframe"
        
        return "unknown"
    
    def get_supported_types(self) -> List[str]:
        """Get list of supported types."""
        return list(self._handlers.keys())
    
    def list_handlers(self) -> Dict[str, Type[TypeHandler]]:
        """Get all registered handlers."""
        return dict(self._handlers)
    
    def _update_detectors(self) -> None:
        """Update the ordered list of detectors."""
        self._detectors = [(name, handler) for name, handler in self._handlers.items()]


# Global registry instance
_global_registry = TypeHandlerRegistry()

# Convenience functions for direct registry access
def register_type_handler(type_name: str, handler: Type[TypeHandler]) -> None:
    """Register a type handler."""
    _global_registry.register_handler(type_name, handler)

def unregister_type_handler(type_name: str) -> None:
    """Unregister a type handler."""
    _global_registry.unregister_handler(type_name)

def list_type_handlers() -> Dict[str, Type[TypeHandler]]:
    """List all registered type handlers."""
    return _global_registry.list_handlers()

# TypeRegistry is now a simple alias for backward compatibility only where needed
class TypeRegistry:
    """Simplified TypeRegistry for direct access to global registry."""
    
    @classmethod
    def register_handler(cls, type_name: str, handler: Type[TypeHandler]) -> None:
        """Register a type handler."""
        return _global_registry.register_handler(type_name, handler)
    
    @classmethod
    def get_handler(cls, type_name: str) -> Optional[Type[TypeHandler]]:
        """Get handler for a type."""
        return _global_registry.get_handler(type_name)
    
    @classmethod
    def detect_type(cls, data: Any) -> str:
        """Detect type of data."""
        return _global_registry.detect_type(data)
    
    @classmethod
    def get_supported_types(cls) -> List[str]:
        """Get list of supported types."""
        return _global_registry.get_supported_types()
    
    @classmethod
    def list_handlers(cls) -> Dict[str, Type[TypeHandler]]:
        """Get all registered handlers."""
        return _global_registry.list_handlers()
