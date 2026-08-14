"""Lightweight network-artifact version constants.

Kept separate from implementation modules so cache identity can be assembled
without eagerly importing GeoPandas/SciPy on the legacy backend.
"""

COLUMNAR_NETWORK_BUILDER_VERSION = "columnar-network-v1"

__all__ = ["COLUMNAR_NETWORK_BUILDER_VERSION"]
