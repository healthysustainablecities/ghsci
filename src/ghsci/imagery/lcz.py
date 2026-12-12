"""Local climate zones: the published global map, ranked by the heat each zone keeps."""

from __future__ import annotations

import numpy as np

#: Demuzere et al. (2022), Earth System Science Data 14:3835, CC BY 4.0
#: (https://doi.org/10.5281/zenodo.8419340).
URL = "https://zenodo.org/records/8419340/files/lcz_filter_v3.tif"
VERSION = "v3.0.0"
#: The zones from the one that keeps the least heat to the one that keeps the most, in
#: legacy's order (branch ``earth-engine``, ``_earth_engine_indicators.py:1816-1861``).
_HEAT_ORDER = (17, 11, 12, 13, 14, 9, 6, 16, 7, 4, 5, 10, 8, 1, 3, 2, 15)
#: A zone's rank, 1 to 17, by its number; NaN for no zone. Both heat methods' table.
RANK = np.full(len(_HEAT_ORDER) + 1, np.nan)
RANK[list(_HEAT_ORDER)] = np.arange(1, len(_HEAT_ORDER) + 1)
