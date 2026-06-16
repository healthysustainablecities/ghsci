"""The legacy GHSCI v0 "definition of open space" — tag criteria + thresholds.

Transcribed **verbatim** from the legacy reference
``process/configuration/templates/osm_open_space.yml`` (the authoritative
``healthysustainablecities/global-indicators`` checkout). The open-space
*algorithm* (``open_space.py``) reads only from this module, so the definition
is a single swappable block: a future taxonomy is a new ``OpenSpaceDefinition``
instance, no algorithm change.

Every set is a ``frozenset`` of OSM tag *values*; the algorithm tests
membership (``tags.get(key) in SET``) or presence (``tags.get(key) is not
None``), exactly as the legacy SQL did (``key IN (...)`` / ``key IS NOT NULL``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from ghsci._hashing import canonical_blob

# --- Inclusion (legacy ``open_space`` table WHERE clause) -------------------
# os_inclusion: p.leisure IS NOT NULL OR p.beach IS NOT NULL
#               OR p.place = 'square' OR p.highway = 'pedestrian'
# OR landuse IN (os_landuse) OR boundary IN (os_boundary)
INCLUDE_PRESENT_KEYS: frozenset[str] = frozenset({"leisure", "beach"})
INCLUDE_PLACE: frozenset[str] = frozenset({"square"})
INCLUDE_HIGHWAY: frozenset[str] = frozenset({"pedestrian"})
OS_LANDUSE: frozenset[str] = frozenset(
    {
        "common",
        "conservation",
        "forest",
        "garden",
        "leisure",
        "park",
        "recreation_ground",
        "sport",
        "trees",
        "village_green",
        "winter_sports",
        "wood",
        "dog_park",
        "nature_reserve",
        "off_leash",
        "sports_centre",
        "riverbank",
        "beach",
    }
)
OS_BOUNDARY: frozenset[str] = frozenset(
    {
        "national_park",
        "nature_reserve",
        "forest",
        "state_forest",
        "state_park",
        "regional_park",
        "park",
        "county_park",
    }
)

# --- Exclusion (legacy ``not_open_space`` mask, subtracted from each OS) -----
# os_excluded_keys: "military"/"agricultural"/"forestry" IS NOT NULL
# os_excluded_values: access IN (...) OR landuse IN (...)
EXCLUDE_PRESENT_KEYS: frozenset[str] = frozenset(
    {"military", "agricultural", "forestry"}
)
EXCLUDE_ACCESS: frozenset[str] = frozenset(
    {"employee", "no", "private", "privates", "staff"}
)
EXCLUDE_LANDUSE: frozenset[str] = frozenset({"military", "industrial"})

# --- Water feature flag (legacy ``water_feature``) --------------------------
# natural/landuse/leisure IN os_water OR sport IN os_water_sports
# OR beach/river/water/waterway/wetland IS NOT NULL
OS_WATER: frozenset[str] = frozenset(
    {
        "atoll",
        "awash_rock",
        "bay",
        "coastal",
        "coastline",
        "coastline_old",
        "glacier",
        "high-water",
        "hot_spring",
        "island",
        "islet",
        "lake",
        "marsh",
        "oasis",
        "old_coastline_import",
        "peninsula",
        "pond",
        "river",
        "river_terrace",
        "riverbank",
        "riverbed",
        "shoal",
        "spring",
        "strait",
        "stream",
        "swamp",
        "swimming_pool",
        "underwater_rock",
        "unprotected_spring",
        "unprotected_well",
        "water",
        "water_park",
        "waterfall",
        "waterhole",
        "waterway",
        "wetland",
    }
)
OS_WATER_SPORTS: frozenset[str] = frozenset(
    {
        "swimming",
        "surfing",
        "canoe",
        "scuba_diving",
        "rowing",
        "sailing",
        "fishing",
        "water_ski",
        "water_sports",
        "diving",
        "windsurfing",
        "canoeing",
        "kayak",
    }
)
WATER_PRESENT_KEYS: frozenset[str] = frozenset(
    {"beach", "river", "water", "waterway", "wetland"}
)

# --- Linear features, plural (legacy ``linear_features`` — pure water lines) -
# waterway/natural/landuse/leisure IN os_linear
OS_LINEAR: frozenset[str] = frozenset(
    {
        "river",
        "riverbank",
        "riverbed",
        "strait",
        "waterway",
        "stream",
        "ditch",
        "drain",
        "canal",
        "rapids",
        "drystream",
        "brook",
        "derelict_canal",
        "fairway",
    }
)

# --- Public-access NOT-IN map (legacy ``public_not_in``) --------------------
# A polygon is public only if, for every key here, its value is NULL or NOT IN
# the set — AND golf IS NULL AND water_feature = FALSE (handled in algorithm).
PUBLIC_NOT_IN: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "amenity": frozenset(
            {
                "aged_care",
                "animal_boarding",
                "allotments",
                "bank",
                "bar",
                "biergarten",
                "boatyard",
                "carpark",
                "childcare",
                "casino",
                "church",
                "club",
                "club_house",
                "college",
                "conference_centre",
                "embassy",
                "fast_food",
                "garden_centre",
                "grave_yard",
                "hospital",
                "gym",
                "kindergarten",
                "monastery",
                "motel",
                "nursing_home",
                "parking",
                "parking_space",
                "prison",
                "retirement",
                "retirement_home",
                "retirement_village",
                "school",
                "scout_hut",
                "university",
            }
        ),
        "leisure": frozenset(
            {
                "garden",
                "golf_course",
                "horse_riding",
                "pitch",
                "racetrack",
                "summer_camp",
                "sports_club",
                "stadium",
                "sports_centre",
            }
        ),
        "building": frozenset({"yes"}),
        "area": frozenset({"school"}),
        "natural": frozenset(
            {
                "fell",
                "bay",
                "bog",
                "cliff",
                "geyser",
                "reef",
                "scrub",
                "sinkhole",
                "strait",
                "volcano",
                "wetland",
                "wood",
                "water",
            }
        ),
        "recreation_ground": frozenset(
            {
                "showground",
                "school_playing_field",
                "horse_racing",
                "show_grounds",
                "school_playing_fields",
            }
        ),
        "sport": frozenset(
            {
                "archery",
                "badminton",
                "bocce",
                "boules",
                "bowls",
                "croquet",
                "dog_racing",
                "equestrian",
                "futsal",
                "gokarts",
                "golf",
                "greyhound_racing",
                "horse_racing",
                "karting",
                "lacross",
                "lacrosse",
                "lawn_bowls",
                "motocross",
                "motor",
                "motorcycle",
                "polo",
                "shooting",
                "snooker",
                "trugo",
            }
        ),
        "access": frozenset({"customers", "private", "no"}),
        "tourism": frozenset(
            {
                "alpine_hut",
                "apartment",
                "aquarium",
                "bed_and_breakfast",
                "caravan_site",
                "chalet",
                "gallery",
                "guest_house",
                "hostel",
                "hotel",
                "information",
                "motel",
                "museum",
                "theme_park",
                "zoo",
            }
        ),
        "garden:type": frozenset(
            {
                "residential",
                "residental",
                "private",
                "commercial",
                "pub",
                "school",
                "roof_garden",
            }
        ),
    }
)


@dataclass(frozen=True)
class OpenSpaceDefinition:
    """A complete, swappable open-space definition (criteria + thresholds).

    ``LEGACY`` below is the GHSCI v0 definition. A future variant is a new
    instance; the algorithm depends only on these fields.
    """

    # Inclusion
    include_present_keys: frozenset[str]
    include_place: frozenset[str]
    include_highway: frozenset[str]
    landuse: frozenset[str]
    boundary: frozenset[str]
    # Exclusion mask
    exclude_present_keys: frozenset[str]
    exclude_access: frozenset[str]
    exclude_landuse: frozenset[str]
    # Water
    water: frozenset[str]
    water_sports: frozenset[str]
    water_present_keys: frozenset[str]
    # Linear (plural — pure water lines)
    linear: frozenset[str]
    # Public-access NOT-IN map
    public_not_in: Mapping[str, frozenset[str]]
    # Thresholds (legacy ``linear_feature_criteria`` + re-acceptance constants,
    # all in metres / hectares — legacy ran in the city's projected CRS).
    linear_area_ha: float = 0.5
    linear_roundness: float = 0.25
    accept_diameter_m: float = 800.0
    accept_intersect_frac: float = 0.2
    accept_conjoint_m: float = 50.0
    accept_contain_ha: float = 0.4
    min_public_ha: float = 0.001
    name: str = "legacy_v0"


LEGACY = OpenSpaceDefinition(
    include_present_keys=INCLUDE_PRESENT_KEYS,
    include_place=INCLUDE_PLACE,
    include_highway=INCLUDE_HIGHWAY,
    landuse=OS_LANDUSE,
    boundary=OS_BOUNDARY,
    exclude_present_keys=EXCLUDE_PRESENT_KEYS,
    exclude_access=EXCLUDE_ACCESS,
    exclude_landuse=EXCLUDE_LANDUSE,
    water=OS_WATER,
    water_sports=OS_WATER_SPORTS,
    water_present_keys=WATER_PRESENT_KEYS,
    linear=OS_LINEAR,
    public_not_in=PUBLIC_NOT_IN,
)


def fingerprint_material(defn: OpenSpaceDefinition) -> bytes:
    """Stable bytes identifying ``defn`` — feeds ``source_fingerprint`` so any
    change to the definition forces a re-derive (idempotency-key correctness)."""
    payload = {
        "name": defn.name,
        "include_present_keys": sorted(defn.include_present_keys),
        "include_place": sorted(defn.include_place),
        "include_highway": sorted(defn.include_highway),
        "landuse": sorted(defn.landuse),
        "boundary": sorted(defn.boundary),
        "exclude_present_keys": sorted(defn.exclude_present_keys),
        "exclude_access": sorted(defn.exclude_access),
        "exclude_landuse": sorted(defn.exclude_landuse),
        "water": sorted(defn.water),
        "water_sports": sorted(defn.water_sports),
        "water_present_keys": sorted(defn.water_present_keys),
        "linear": sorted(defn.linear),
        "public_not_in": {k: sorted(v) for k, v in sorted(defn.public_not_in.items())},
        "thresholds": [
            defn.linear_area_ha,
            defn.linear_roundness,
            defn.accept_diameter_m,
            defn.accept_intersect_frac,
            defn.accept_conjoint_m,
            defn.accept_contain_ha,
            defn.min_public_ha,
        ],
    }
    return canonical_blob(payload)


__all__ = ["LEGACY", "OpenSpaceDefinition", "fingerprint_material"]
