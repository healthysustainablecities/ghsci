"""Observation-key vocabulary ``UrbanHeatLoader`` shares with the heat indicators.

A module of its own, importing nothing: the indicators' code hash follows their
imports, and reading one name from the loader would re-key every indicator on any edit
to the loader or to what it imports."""

from __future__ import annotations

#: Heat's population and land inputs, as observations on the project's cells.
DENSITY_KEY = "pop_density"
LAND_SHARE_KEY = "heat_land_share"
LCZ_KEY = "lcz_rank"
VULNERABLE_KEY = "popv_pct"
DEPENDENCY_KEY = "cdr"

#: Legacy's own results, by its name for them: the observation the loader writes. The
#: index slugs publish these.
LEGACY_RESULT_KEYS = {
    "hei": "legacy_exposure_index",
    "hsi": "legacy_sensitivity_index",
    "aci": "legacy_adaptive_capability_index",
    "guhvi": "legacy_guhvi",
    "guhvi_class": "legacy_guhvi_class",
}

#: Legacy's inputs (``legacy_heat_index.INPUTS`` keys, and the land share) and the
#: observation and unit each is written as on the project's cells.
INPUT_COLUMNS = {
    "lst": ("lst_c", "degC"),
    "lsa": ("albedo", "fraction"),
    "ndvi": ("ndvi_hot", "NDVI"),
    "ndbi": ("ndbi", "NDBI"),
    "lcz": (LCZ_KEY, "rank"),
    "popd": (DENSITY_KEY, "people/km2"),
    "popv": (VULNERABLE_KEY, "percent_0_100"),
    "cdr": (DEPENDENCY_KEY, "percent"),
    "shdi": ("shdi", "score_0_100"),
    "imr": ("imr", "score_0_100"),
    "land": (LAND_SHARE_KEY, "fraction"),
}
