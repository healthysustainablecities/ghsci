
# factory.py

import os
from typing import Any, Dict, Optional, Union

from ghsci.spatial.core.datasources.constants import (
    BACKEND_TYPES,
    GEOJSON,
    GEOPANDAS,
    OSM,
    PBF,
    RASTER,
    RESULTSET_TYPES,
    SOURCE_TYPES,
    VECTOR,
)

from .backend.base import BACKEND_REGISTRY
from .source.base import DATASOURCE_REGISTRY, DataSource

class DataFactory:
    @staticmethod
    def _infer_types_from_path(path: str) -> tuple[Optional[str], Optional[str]]:
        ext = os.path.splitext(path)[1].lower()
        if ext == ".pbf":
            return OSM, PBF
        if ext == ".geojson":
            return VECTOR, GEOJSON
        if ext in [".tif", ".tiff"]:
            return RASTER, None
        return None, None

    @staticmethod
    def _auto_detect_types(options: dict) -> dict:
        options = dict(options)  # shallow copy
        if ("type" not in options and ("source" not in options or "type" not in options.get("source", {}))) or "backend" not in options:
            path = options.get("path")
            if path:
                inferred_type, inferred_backend = DataFactory._infer_types_from_path(path)
                options.setdefault("source", {})
                if "source" in options:
                    options["source"].setdefault("type", inferred_type)
                else:
                    options["type"] = inferred_type
                if "backend" not in options and inferred_backend:
                    options["backend"] = {"type": inferred_backend}
        return options

    @staticmethod
    def _validate_config(options: dict) -> None:
        ds_type = options.get('type')
        if 'source' in options and isinstance(options['source'], dict):
            ds_type = options['source'].get('type', ds_type)
        missing = [k for k in ("type", "backend") if k not in options and (k != "type" or not ds_type)]
        if missing:
            raise ValueError(f"Missing required config keys: {missing}. Could not infer from path.")
        if ds_type not in SOURCE_TYPES:
            raise ValueError(f"Unknown source type: {ds_type}. Available: {SOURCE_TYPES}")
        if "type" not in options["backend"]:
            raise ValueError("Missing 'type' in backend config.")
        if options["backend"]["type"] not in BACKEND_TYPES:
            raise ValueError(f"Unknown backend: {options['backend']['type']}. Available: {BACKEND_TYPES}")

    @staticmethod
    def _resolve_resultset(options: dict, resultset: Optional[str]) -> str:
        resolved = resultset or options.get("resultset", GEOPANDAS)
        if resolved not in RESULTSET_TYPES:
            raise ValueError(f"Unknown resultset: {resolved}. Available: {RESULTSET_TYPES}")
        return resolved

    @classmethod
    def _create_datasource(cls, options: Dict[str, Any]) -> DataSource:
        source_options = options.get('source', {})
        ds_type = source_options.get('type') or options.get('type')
        if not ds_type:
            raise ValueError("Missing 'type' in source configuration.")
        if 'backend' not in options or not isinstance(options['backend'], dict):
            raise ValueError("Missing or invalid 'backend' in datasource configuration")
        ds_cls = DATASOURCE_REGISTRY.get(ds_type)
        bk_options = options['backend']
        bk_type = bk_options.get('type')
        bk_cls = BACKEND_REGISTRY.get(bk_type)
        if not ds_cls:
            available = ", ".join(DATASOURCE_REGISTRY.keys())
            raise ValueError(f"Unknown source type: {ds_type}. Available: {available}")
        if not bk_cls:
            available = ", ".join(BACKEND_REGISTRY.keys())
            raise ValueError(f"Unknown backend: {bk_type}. Available: {available}")
        bk_args = {k: bk_options[k] for k in bk_cls.__init__.__code__.co_varnames if k in bk_options and k != 'self'}
        try:
            backend = bk_cls(bk_options)
        except TypeError as e:
            raise ValueError(f"Backend initialization error: {str(e)}")
        return ds_cls(backend, source_options)

    @classmethod
    def fetch_data(
        cls,
        options: Union[dict, str, None] = None,
        resultset: Optional[str] = None,
        preprocessing_filter: Optional[str] = None,
        crs: Optional[str] = None,
        postprocessing_filter: Optional[str] = None,
        native: bool = True,
        path: Optional[str] = None,
        backend: Optional[str] = None,
        source: Optional[str] = None,
        **kwargs
    ) -> Any:
        """
        High-level API: load spatial data from a config dict, file path, or keyword arguments.
        """
        # --- Flexible input normalization ---
        if isinstance(options, str):
            path = options
            options = None
        if options is None:
            options = {}
        options = dict(options)  # shallow copy
        # If path is provided, auto-detect everything
        if path:
            inferred_source, inferred_backend = cls._infer_types_from_path(path)
            options.setdefault("source", {})
            if source:
                options["source"]["type"] = source
            elif inferred_source:
                options["source"].setdefault("type", inferred_source)
            options.setdefault("backend", {})
            if backend:
                options["backend"]["type"] = backend
            elif inferred_backend:
                options["backend"].setdefault("type", inferred_backend)
            options["backend"]["path"] = path
        # Allow direct backend/source kwarg overrides
        if backend:
            options.setdefault("backend", {})["type"] = backend
        if source:
            options.setdefault("source", {})["type"] = source
        # Allow passing backend/source/resultset sub-dicts via kwargs
        for k in ("backend", "source", "resultset"):
            if k in kwargs:
                options[k] = kwargs.pop(k)
        # Pass remaining kwargs into backend config (if not already set)
        if "backend" in options:
            for k, v in kwargs.items():
                if k not in options["backend"]:
                    options["backend"][k] = v
        # --- Auto-detect and validate ---
        options = cls._auto_detect_types(options)
        cls._validate_config(options)
        resolved_resultset = cls._resolve_resultset(options, resultset)
        datasource = cls._create_datasource(options)
        result = datasource.load(
            resultset=resolved_resultset,
            preprocessing_filter=preprocessing_filter,
            crs=crs,
            postprocessing_filter=postprocessing_filter,
            native=native
        )
        return result