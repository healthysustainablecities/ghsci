"""Lightweight network-artifact version constants.

Kept separate from implementation modules so cache identity can be assembled
without eagerly importing GeoPandas/SciPy on the legacy backend.
"""

COLUMNAR_NETWORK_BUILDER_VERSION = "columnar-network-v1"
#: The legacy fold on arrays (``spatial/columnar_fold.py``). Bump it with any change
#: that can move a fold network; only fold artifacts built by that engine re-key.
COLUMNAR_FOLD_VERSION = "columnar-fold-v1"

__all__ = ["COLUMNAR_FOLD_VERSION", "COLUMNAR_NETWORK_BUILDER_VERSION"]
