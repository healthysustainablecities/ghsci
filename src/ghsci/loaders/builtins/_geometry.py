"""Geometry serialization shared by every builtin loader.

``curated.feature.geometry_wkb_hex`` is uppercase hex of the shapely WKB. The
encoding lives here once — not copy-pasted per loader — for the same reason as
``_feature_ids.feature_id_for``: the stored format is an on-disk contract, and a
per-loader variant (lowercase, a different WKB dialect) would silently desync the
feature geometry the map read paths decode.
"""

from __future__ import annotations

import shapely.wkb
from shapely.geometry.base import BaseGeometry


def wkb_hex(geom: BaseGeometry) -> str:
    """Uppercase WKB-hex for ``FeatureWrite.geometry_wkb_hex``.

    Byte-identical to the prior inline ``shapely.wkb.dumps(geom).hex().upper()``.
    """
    return shapely.wkb.dumps(geom).hex().upper()
