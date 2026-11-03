"""The destination registry: every destination the catalog measures, declared once.

A destination is a key and a feature filter (as in cityseer's ``accessibility_keys``
or an OSMnx tag predicate), plus the words a reader sees for it and which measures
apply. Every family reads this table:

- ``access`` (routed over the pedestrian network): ``sp_distance_<key>_m``
  (``accessibility``), ``sp_access_<key>_score`` (``access_scores``),
  ``pct_access_500m_<key>_score`` (``grid_accessibility``) and the regional share
  ``pop_pct_access_500m_<key>_score`` (``_rollups``);
- ``count_noun`` (counted in areas): ``grid_dest_count_<key>``, ``dest_count_<key>``,
  ``dest_per_sqkm_<key>`` and ``dest_per_sqkm_per_10kpop_<key>`` (``city_profile``).

So "access to pharmacy" or "count of restaurants" is one row here (and, for a new POI
category, its OSM rule in ``loaders/data/who_destinations.yaml``).

A ``Destination`` is also the routing key itself: frozen and hashed by value, it keys
the run-scoped nearest-destination search, so the grid and sample-point producers of
one destination share one Dijkstra. Its ``criterion or predicate_kind`` is the
``category`` of every distance row's lineage.

This is a public module on purpose. An underscore builtin is shared core, whose edit
recomputes every indicator; this one is hashed only into the families that import
it. ponytail: the copy strings below are part of those families' code identity, so
an edit to portal copy recomputes the access producers too (rare; one-row
extensibility is worth it).
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator


class Access(BaseModel):
    """The words of a routed destination's access family."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    phrase: str
    """Names the destination in every access slug's catalog name ("Distance to
    nearest {phrase}", "Grid-cell access to {phrase}", ...)."""
    label: str
    """The portal label of the access metric."""
    summary: str
    """The portal summary of the access metric, one short sentence."""


class Destination(BaseModel):
    """One destination: its key, which features it is, and which measures apply."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    """The one key every slug of this destination uses."""
    type_slug: Literal["poi", "open_space", "pt_stop"] = "poi"
    """The feature type the destinations are."""
    predicate_kind: Literal[
        "category", "all", "area_ha_ge", "area_ha_at_least", "headway_le"
    ] = "category"
    """How the features are filtered:

    - ``"category"``: ``attributes_json[category_id] == criterion`` (a POI category of
      ``who_destinations.yaml``);
    - ``"all"``: every feature of ``type_slug``;
    - ``"area_ha_ge"``: ``attributes_json[area_ha] >= float(criterion)`` (``>`` under a
      methodology with ``large_open_space_strict``);
    - ``"area_ha_at_least"``: ``attributes_json[area_ha] >= float(criterion)`` under
      every methodology (legacy's green space test is ``aos_ha_public >= 1``);
    - ``"headway_le"``: ``attributes_json[headway_min] <= int(criterion)``."""
    criterion: str = ""
    """The argument of ``predicate_kind``; ``""`` for ``"all"``."""
    required_observation: str | None = None
    """Set: only the features whose observation of this key is 1 are destinations
    (``ndvi_green``, which ``GreennessLoader`` writes on open spaces). The producers
    then read it, so they are scheduled only in a project that produces it."""
    access: Access | None = None
    """Set: the destination is routed (distance, scores, grid and regional shares)."""
    count_noun: str | None = None
    """Set: the destination is counted (grid and regional counts and densities); the
    plural, capitalised noun the count's copy is written with."""

    @model_validator(mode="after")
    def _measured(self) -> Self:
        if not (self.access or self.count_noun):
            raise ValueError(f"{self.key}: a destination produces no indicator")
        # The counts read POI points with their ``category_id``; anything else would
        # count 0 everywhere.
        if self.count_noun and (self.type_slug, self.predicate_kind) != (
            "poi",
            "category",
        ):
            raise ValueError(f"{self.key}: only POI categories are counted")
        return self


# The slug of each family member, one pattern each. ``key`` is a destination's key, or
# ``pt_any``, the better of the GTFS and OpenStreetMap stops (``composites``).


def distance_slug(key: str) -> str:
    return f"sp_distance_{key}_m"


def score_slug(key: str) -> str:
    return f"sp_access_{key}_score"


def grid_access_slug(key: str) -> str:
    return f"pct_access_500m_{key}_score"


def access_share_slug(key: str) -> str:
    return f"pop_pct_access_500m_{key}_score"


def grid_count_slug(key: str) -> str:
    return f"grid_dest_count_{key}"


def count_slug(key: str) -> str:
    return f"dest_count_{key}"


def per_sqkm_slug(key: str) -> str:
    return f"dest_per_sqkm_{key}"


def per_sqkm_per_10kpop_slug(key: str) -> str:
    return f"dest_per_sqkm_per_10kpop_{key}"


def _poi(
    key: str, noun: str, criterion: str | None = None, **access: str
) -> Destination:
    return Destination(
        key=key,
        criterion=criterion or key,
        access=Access(**access) if access else None,
        count_noun=noun,
    )


DESTINATIONS: tuple[Destination, ...] = (
    _poi(
        "fresh_food_market",
        "Fresh food shops and markets",
        phrase="fresh food market",
        label="Access to a fresh food market",
        summary="A fresh food market or supermarket within a 500 m walk.",
    ),
    _poi(
        "convenience",
        "Convenience stores",
        phrase="convenience store",
        label="Access to a convenience store",
        summary="A convenience store within a 500 m walk.",
    ),
    # The taxonomy's ``pt_any`` holds the OpenStreetMap stops only; ``pt_any`` in the
    # access slugs is the better of GTFS and OpenStreetMap (``composites``), so this
    # destination is keyed ``pt_osm_any``.
    _poi(
        "pt_osm_any",
        "Public transport stops",
        criterion="pt_any",
        phrase="public transport (OSM)",
        label="Access to public transport (mapped stops)",
        summary="Any mapped public transport stop within a 500 m walk.",
    ),
    Destination(
        key="public_open_space_any",
        type_slug="open_space",
        predicate_kind="all",
        access=Access(
            phrase="public open space (any size)",
            label="Access to public open space",
            summary="A public open space of any size within a 500 m walk.",
        ),
    ),
    Destination(
        key="public_open_space_large",
        type_slug="open_space",
        predicate_kind="area_ha_ge",
        criterion="1.5",
        access=Access(
            phrase="public open space (>=1.5 ha)",
            label="Access to a large public open space",
            summary="A public open space larger than 1.5 hectares within a 500 m walk.",
        ),
    ),
    # Legacy's large public urban green space (LPUGS): a public open space of at least
    # 1 ha whose annual mean NDVI is green (GreennessLoader's ``ndvi_threshold``, 0.2).
    Destination(
        key="large_public_green_space",
        type_slug="open_space",
        predicate_kind="area_ha_at_least",
        criterion="1.0",
        required_observation="ndvi_green",
        access=Access(
            phrase="large public green space (>=1 ha, NDVI >=0.2)",
            label="Access to a large public green space",
            summary="A green public open space of at least 1 hectare within a 500 m walk.",
        ),
    ),
    Destination(
        key="pt_gtfs_any",
        type_slug="pt_stop",
        predicate_kind="all",
        access=Access(
            phrase="transit stop (GTFS)",
            label="Access to timetabled public transport",
            summary="A timetabled public transport stop within a 500 m walk.",
        ),
    ),
    Destination(
        key="pt_gtfs_freq_30",
        type_slug="pt_stop",
        predicate_kind="headway_le",
        criterion="30",
        access=Access(
            phrase="transit stop (GTFS, headway <=30min)",
            label="Public transport every 30 minutes or better",
            summary="A stop with service every 30 minutes or better, within a 500 m walk.",
        ),
    ),
    Destination(
        key="pt_gtfs_freq_20",
        type_slug="pt_stop",
        predicate_kind="headway_le",
        criterion="20",
        access=Access(
            phrase="transit stop (GTFS, headway <=20min)",
            label="Public transport every 20 minutes or better",
            summary="A stop with service every 20 minutes or better, within a 500 m walk.",
        ),
    ),
    _poi("restaurant", "Restaurants"),
    _poi("cafe", "Cafes"),
    _poi("food_court", "Food courts"),
    _poi("fast_food", "Fast food outlets"),
    _poi("pub", "Pubs"),
    _poi("bar", "Bars"),
)

#: The routed destinations, in registry order.
ROUTED: tuple[Destination, ...] = tuple(d for d in DESTINATIONS if d.access)
#: The counted destinations, in registry order.
COUNTED: tuple[Destination, ...] = tuple(d for d in DESTINATIONS if d.count_noun)

__all__ = [
    "COUNTED",
    "DESTINATIONS",
    "ROUTED",
    "Access",
    "Destination",
    "access_share_slug",
    "count_slug",
    "distance_slug",
    "grid_access_slug",
    "grid_count_slug",
    "per_sqkm_per_10kpop_slug",
    "per_sqkm_slug",
    "score_slug",
]
