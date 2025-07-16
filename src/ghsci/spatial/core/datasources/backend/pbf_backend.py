# backend/pbf_backend.py

import os

import geoarrow.pyarrow.io
import quackosm as qosm
import duckdb
from typing import Optional, Any

from .base import Backend, register_backend
from ghsci.settings import core_config
from ghsci.spatial.db.connection import DuckDBConnection
from ghsci.spatial.core.datasources.constants import GEOPANDAS, DUCKDB, OSMNX
import osmnx as ox

@register_backend('pbf')
class PBFBackend(Backend[Any]):
    """
    Backend for OSM PBF files.
    - 'geopandas': returns a GeoDataFrame
    - 'duckdb': loads the PBF into DuckDB and returns the connection
    If duckdb_url is not set, uses the main DB from core_config.
    """
    supported_resultset_types = [GEOPANDAS, DUCKDB, OSMNX]

    def __init__(self, options: dict):
        """
        Initialize PBFBackend with backend options dict.
        Requires 'path' (str), and optionally 'duckdb_url' (str).
        """
        self.options = options
        self.path: str = str(self.options.get('path'))
        if not self.path:
            raise ValueError("PBFBackend: 'path' must be a non-empty string in backend config.")
        

    def load(self, resultset: str = GEOPANDAS, preprocessing_filter: Optional[str] = None) -> Any:
        """
        Load OSM PBF data.

        Args:
            resultset: 'geopandas' or 'duckdb'.
            preprocessing_filter: Optional filter expression (not supported for PBFBackend).
        Returns:
            GeoDataFrame or DuckDBPyConnection
        Raises:
            ValueError: If resultset is not supported.
        """
        if preprocessing_filter is not None:
            raise NotImplementedError("Filtering is not supported for PBFBackend.")
        
        if resultset == OSMNX:
            raise NotImplementedError("PBFBackend: OSMNX resultset is not implemented. You must implement logic to return a graph object from PBF.")
        
        if resultset == DUCKDB:
            duckdb_url = str(self.options.get('duckdb_url', core_config.db_url))
            if duckdb_url == str(core_config.db_url):
                conn = DuckDBConnection().conn
            else:
                conn = duckdb.connect(duckdb_url)
            qosm.convert_pbf_to_duckdb(
                self.path,
                duckdb_table_name="osm",
                result_file_path=core_config.db_url
            )
            return conn
        if resultset == GEOPANDAS:
            return qosm.convert_pbf_to_geodataframe(self.path)
        raise ValueError(f"Result type '{resultset}' not supported by PBFBackend. Supported types: {self.supported_resultset_types}.")