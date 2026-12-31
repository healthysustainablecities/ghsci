"""GHSCI — Global Healthy and Sustainable Cities Indicators (v2 rebuild).

Public submodules ship progressively per
``docs/architecture/20_MIGRATION_STRATEGY.md``:

- ``ghsci.catalog`` — Layer A2 read-only registries (M1).
- ``ghsci.testing`` — test factories + assertion helpers (M0).
- ``ghsci.storage`` — repository ports + adapters (M0 stubs; M2 shapes; M4 DuckDB).
- ``ghsci.settings`` — typed ``ProjectConfig`` + ``DeploymentConfig`` (M1).
- ``ghsci.loaders`` — typed ``@source_loader`` modules (M5+).
- ``ghsci.indicators`` — typed ``@indicator`` modules (M5+).
- ``ghsci.orchestration`` — orchestrator + run/task DAG (M6).
- ``ghsci.api`` — FastAPI surface (M1+).
- ``ghsci.reports`` — typed ``@report`` modules + renderers (M12).
"""

import os as _os
import sys as _sys

# GDAL opens a file as whatever its content says, and these formats are pointers:
# to another file (OGR_VRT), a command to run (GDALG) or a web service (the rest).
# None is needed here; raster VRT is another driver, which the imagery uses. A
# GeoPackage is a database, and SpatiaLite would let its tables read other files.
# GDAL reads both when it first loads, so they are set here, which every process
# imports before anything that loads it. An operator's own GDAL_SKIP is kept.
_skipped = _os.environ.get("GDAL_SKIP", "").replace(",", " ").split()
for _driver in ("OGR_VRT", "GDALG", "WFS", "OAPIF", "OGCAPI", "CSW", "NGW"):
    if _driver not in _skipped:
        _skipped.append(_driver)
_os.environ["GDAL_SKIP"] = ",".join(_skipped)
_os.environ["SPATIALITE_LOAD"] = "NO"

# Transformation grids fetched on one machine and not another move the points of a
# file in a local datum by metres. A pyproj imported earlier has read the variable.
_os.environ["PROJ_NETWORK"] = "OFF"
if "pyproj" in _sys.modules:
    _sys.modules["pyproj"].network.set_network_enabled(False)
del _os, _sys, _skipped, _driver
