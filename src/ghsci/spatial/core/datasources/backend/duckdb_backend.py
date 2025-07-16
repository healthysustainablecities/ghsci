# backend/duckdb_backend.py

from typing import Any, Optional

import duckdb
import geoarrow.pyarrow
import geopandas as gpd
import shapely

from ghsci.settings import core_config
from ghsci.spatial.core.datasources.constants import GEOARROW, GEOPANDAS
from ghsci.spatial.db.connection import DuckDBConnection

from .base import Backend, register_backend

@register_backend('duckdb')
class DuckDBBackend(Backend[Any]):
    """
    Backend for loading spatial data from DuckDB using an arbitrary SQL query or a table name.
    The query must return a geometry column named 'geometry'.
    Filtering and transformation should be handled in the query or at the DataSource layer.
    """
    supported_resultset_types = [GEOPANDAS, GEOARROW]

    def __init__(self, options: dict):
        """
        Initialize DuckDBBackend with backend options dict.
        Requires 'db_url' (str), and either 'query' or 'table'.
        """
        self.options = options
        db_url = self.options.get('db_url')
        query = self.options.get('query')
        table = self.options.get('table')
        if not isinstance(db_url, str) or not db_url:
            raise ValueError("DuckDBBackend: 'db_url' must be a non-empty string in backend config.")
        # Use singleton connection if db_url matches core_config.db_url
        if db_url == getattr(core_config, 'db_url', None):
            self.conn = DuckDBConnection().conn
        else:
            self.conn = duckdb.connect(db_url)
            self.conn.execute("INSTALL spatial; LOAD spatial;")
            self.conn.execute("CALL register_geoarrow_extensions()")
        if query:
            self.query = query
        elif table:
            self.query = f"SELECT * FROM {table}"
        else:
            raise ValueError("DuckDBBackend: Either 'query' or 'table' must be provided in backend config.")

    def load(self, resultset: str = GEOPANDAS, preprocessing_filter: Optional[str] = None) -> Any:
        """
        Load data from DuckDB in the requested format.

        Args:
            resultset: 'geopandas' (default) or 'geoarrow'.
            preprocessing_filter: Optional SQL WHERE clause to filter the query results.
        Returns:
            GeoDataFrame or pyarrow.Table.
        Raises:
            ValueError: If resultset is not supported or if the table does not exist.
        """
        query = self.query
        
        if preprocessing_filter:
            if 'where' not in query.lower():
                query += f" WHERE {preprocessing_filter}"
            else:
                query += f" AND {preprocessing_filter}"
        try:
            if resultset == GEOARROW:
                arrow_table = self.conn.execute(query).fetch_arrow_table()
                if 'geometry' in arrow_table.column_names:
                    try:
                        geo_col = geoarrow.pyarrow.as_geoarrow(arrow_table['geometry'])
                        arrow_table = arrow_table.set_column(
                            arrow_table.schema.get_field_index('geometry'),
                            'geometry',
                            geo_col
                        )
                    except Exception as e:
                        import warnings
                        warnings.warn(f"Failed to convert 'geometry' column to GeoArrow extension array: {e}")
                return arrow_table
            elif resultset == GEOPANDAS:
                
                wrapped_query = f"SELECT *, ST_AsWKB(geometry) AS geometry_wkb FROM ({query}) as subq"
                
                df = self.conn.execute(wrapped_query).fetchdf()
                
                df['geometry'] = shapely.from_wkb([
                    bytes(x) if isinstance(x, bytearray) else x for x in df['geometry_wkb']
                ])
                gdf = gpd.GeoDataFrame(df.drop(columns=['geometry_wkb']), geometry='geometry', crs='EPSG:4326')
                return gdf
            else:
                raise ValueError(f"Resultset '{resultset}' not supported by DuckDBBackend. Supported types: {self.supported_resultset_types}.")
        except duckdb.CatalogException as e:
            if "does not exist" in str(e):
                raise ValueError(f"DuckDB table referenced in query does not exist: {e}") from e
            else:
                raise ValueError(f"DuckDB catalog error: {e}") from e
        except duckdb.ParserException as e:
            raise ValueError(f"DuckDB SQL syntax error: {e}") from e
        except duckdb.Error as e:
            raise ValueError(f"DuckDB error: {e}") from e