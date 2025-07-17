"""
CRS transformation utilities for spatial data.
"""

CRS_TRANSFORMERS = {}

def register_crs_transformer(resultset):
    """Decorator to register a CRS transformer for a result type."""
    def decorator(func):
        CRS_TRANSFORMERS[resultset] = func
        return func
    return decorator

@register_crs_transformer("geopandas")
def _geopandas_to_crs(data, crs):
    if crs is None:
        return data
    return data.to_crs(crs)

# Example placeholder for geoarrow (not implemented)
@register_crs_transformer("geoarrow")
def _geoarrow_to_crs(data, crs):
    raise NotImplementedError("CRS transformation for geoarrow is not implemented.")

@register_crs_transformer("ndarray")
def _ndarray_to_crs(data, crs):
    raise NotImplementedError("CRS transformation for raster/ndarray is not supported.")

def transform_to_crs(data, crs, resultset):
    """
    Transform data to the given CRS if supported for the resultset.
    Args:
        data: The spatial data object.
        crs: The target CRS (e.g., 'EPSG:4326').
        resultset: The type of result (e.g., 'geopandas', 'geoarrow', 'ndarray').
    Returns:
        Data transformed to the target CRS, if supported.
    Raises:
        ValueError or NotImplementedError if transformation is not supported.
    """
    if crs is None:
        return data
    transformer = CRS_TRANSFORMERS.get(resultset)
    if transformer is None:
        raise ValueError(f"CRS transformation not supported for resultset: {resultset}")
    return transformer(data, crs) 