"""Constants for spatial indicators module.

Centralized constants to avoid hardcoded values throughout the codebase.
"""

# CRS Constants
DEFAULT_CRS = "EPSG:4326"
DEFAULT_SCHEMA = "public"
DEFAULT_GEOMETRY_COLUMN = "geometry"

# Hash and Cache Constants
SHORT_HASH_LENGTH = 8
CACHE_KEY_HASH_LENGTH = 16

# Raster/Grid Constants
MAX_INTERMEDIATE_CELLS = 2_000_000
