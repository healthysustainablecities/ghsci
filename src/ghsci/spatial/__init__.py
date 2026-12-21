"""Spatial core — geometry + network-artifact helpers shared across subsystems.

Owned by neither loaders nor indicators: both consume it (NetworkLoader /
SamplePointLoader on the ingest side; the accessibility producers + covariates
on the compute side), so it lives in a neutral package. This placement is
load-bearing for cache correctness: ``ghsci.indicators._input_fingerprint``
hashes this package into every indicator's code-identity term, so editing any
module here busts the indicator result cache exactly like an in-package edit —
no per-module allowlist to keep in sync.

Keep this package's module-level imports free of ``ghsci.indicators``. Its imports
from ``ghsci.loaders`` are the light key modules (``_heat_keys``, ``_custom_area_file``),
and two imports are deferred into a function (the profile resolver and
``ghsci.indicators.reporting_scope``). Entry points that need the
indicators' or loaders' shapes wrap these helpers on their own side, e.g.
``loaders/builtins/_network_result.py``).
"""

from ghsci.spatial.geo import reproject
from ghsci.spatial.network_io import (
    NetworkTables,
    load_network_tables_from_feature,
    network_crs,
    require_target_crs,
    write_network_parquet,
)

__all__ = [
    "load_network_tables_from_feature",
    "network_crs",
    "NetworkTables",
    "reproject",
    "require_target_crs",
    "write_network_parquet",
]
