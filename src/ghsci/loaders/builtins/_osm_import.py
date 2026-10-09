"""What legacy GHSCI's OSM import (osm2pgsql) leaves out, shared by the loaders that
reproduce it under ``osm_model="legacy"``.

Legacy imports OSM with ``osm2pgsql --hstore`` into a point, a line and a polygon
table. osm2pgsql fills only the columns of its default style; every other tag stays in
the ``tags`` hstore. Legacy's ``_02`` then ADDS a column for each tag key its
open-space definition requires (``os_required``), which nothing fills, so every
condition on such a key (``golf IS NULL``, ``playground IS NOT NULL``, a destination
rule on ``supermarket``) sees NULL for every element, whatever OSM says.
"""

from __future__ import annotations

#: The ``os_required`` keys that are not osm2pgsql default-style columns, so legacy's
#: tables hold them empty. Measured on Las Palmas: playground (4 polygons carry it in
#: the extract, 0 in legacy's table), golf (1, 0), cuisine (5, 0), swimming_pool (2, 0)
#: and garden:type (2, 0); the others (beach, river, recreation_ground, agricultural,
#: forestry, supermarket, community_centre, place_of_worship, gambling) are in no
#: element there and are known from the default style, which has no such column.
LEGACY_UNIMPORTED_KEYS = frozenset(
    {
        "agricultural",
        "beach",
        "community_centre",
        "cuisine",
        "forestry",
        "gambling",
        "garden:type",
        "golf",
        "place_of_worship",
        "playground",
        "recreation_ground",
        "river",
        "supermarket",
        "swimming_pool",
    }
)
