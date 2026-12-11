"""Observation-key vocabulary ``UrbanHeatLoader`` shares with the heat indicators.

A module of its own, importing nothing: the indicators' code hash follows their
imports, and reading one name from the loader would re-key every indicator on any edit
to the loader or to what it imports."""

from __future__ import annotations

#: What marks a satellite layer measured on a cell's own pixels, beside the same key
#: on the squares of the index.
OWN_PIXELS = "_cell"

#: Heat's population and land inputs, as observations on the project's cells.
DENSITY_KEY = "pop_density"
LAND_SHARE_KEY = "heat_land_share"
LCZ_KEY = "lcz_rank"
VULNERABLE_KEY = "popv_pct"
DEPENDENCY_KEY = "cdr"
