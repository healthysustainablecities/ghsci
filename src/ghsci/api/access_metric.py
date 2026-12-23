"""Which indicators the Analysis page reads through an access view.

A share of people within reach of a destination can be read at any walking
distance (``GET …/access/{key}/view``). The page needs the destination of the
indicator on the map; it is said here, so no client takes a slug apart. Beside
``metric_distribution`` for the same reason: an edit in ``ghsci.indicators`` puts
every stored result out of date.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from types import MappingProxyType

from ghsci.indicators.builtins.custom_areas import AREA_MAPS, area_slug
from ghsci.indicators.builtins.destinations import (
    DESTINATIONS,
    access_share_slug,
    grid_access_slug,
)

OPENS_AREAS = AREA_MAPS["walkability"]
"""The figure a project that reports by its areas opens on."""


@lru_cache(maxsize=1)
def access_keys() -> Mapping[str, str]:
    """The destination of each access indicator on the grid and on custom areas."""
    return MappingProxyType(
        {
            slug: key
            for key in (*(d.key for d in DESTINATIONS), "pt_any")
            for slug in (grid_access_slug(key), area_slug(access_share_slug(key)))
        }
    )


__all__ = ["OPENS_AREAS", "access_keys"]
