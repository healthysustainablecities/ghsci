"""The destination registry: every destination the catalog measures, declared once.

A destination is a key and a feature filter (as in cityseer's ``accessibility_keys``
or an OSMnx tag predicate), plus the words a reader sees for it and which measures
apply. Every family reads this table:

- ``access`` (every destination is routed over the pedestrian network):
  ``sp_distance_<key>_m`` (``accessibility``), ``sp_access_<key>_score``
  (``access_scores``), ``pct_access_500m_<key>_score`` (``grid_accessibility``),
  and the regional share ``pop_pct_access_500m_<key>_score`` (``_rollups``).

So "access to pharmacy" is one row here (and, for a new POI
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

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ghsci.indicators._metric_labels import Group


class Access(BaseModel):
    """The words of a routed destination's access family."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    phrase: str
    """Names the destination in every access slug's catalog name ("Distance to
    nearest {phrase}", "Grid-cell access to {phrase}", ...)."""
    noun: str
    """The destination in a reader's words, after "the nearest" ("bar")."""
    indefinite: str
    """The same with its article, after "within 500 m of" ("a bar")."""
    label: str
    """The portal label of the access metric."""
    short_label: str | None = None
    group: Group | None = None
    order: int = 0
    """Its short name and place in the lists (``MetricLabel``); a published one has all
    three."""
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
    published: bool = True
    """False: computed (``pt_any`` and the legacy downloads read it) but with no card of
    its own, because another card already tells the same story."""
    access: Access
    """The destination's access family (distance, scores, grid and regional shares)."""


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


def _poi(
    key: str, criterion: str | None = None, published: bool = True, **access: Any
) -> Destination:
    return Destination(
        key=key,
        criterion=criterion or key,
        published=published,
        access=Access(**access),
    )


DESTINATIONS: tuple[Destination, ...] = (
    _poi(
        "fresh_food_market",
        phrase="fresh food market",
        noun="fresh food market",
        indefinite="a fresh food market",
        label="Access to a fresh food market",
        short_label="Food market",
        group=Group.FOOD_SHOPS,
        order=1,
        summary="A fresh food market or supermarket within a 500 m walk.",
    ),
    _poi(
        "convenience",
        phrase="convenience store",
        noun="convenience store",
        indefinite="a convenience store",
        label="Access to a convenience store",
        short_label="Convenience store",
        group=Group.FOOD_SHOPS,
        order=2,
        summary="A convenience store within a 500 m walk.",
    ),
    # The taxonomy's ``pt_any`` holds the OpenStreetMap stops only; ``pt_any`` in the
    # access slugs is the better of GTFS and OpenStreetMap (``composites``), so this
    # destination is keyed ``pt_osm_any``.
    _poi(
        "pt_osm_any",
        criterion="pt_any",
        published=False,
        phrase="public transport (OSM)",
        noun="mapped public transport stop",
        indefinite="a mapped public transport stop",
        label="Access to public transport (mapped stops)",
        summary="Any mapped public transport stop within a 500 m walk.",
    ),
    Destination(
        key="public_open_space_any",
        type_slug="open_space",
        predicate_kind="all",
        access=Access(
            phrase="public open space (any size)",
            noun="public open space",
            indefinite="a public open space",
            label="Access to public open space",
            short_label="Any size",
            group=Group.OPEN_SPACE,
            order=1,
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
            noun="large public open space",
            indefinite="a large public open space",
            label="Access to a large public open space",
            short_label="Large",
            group=Group.OPEN_SPACE,
            order=2,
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
            noun="large public green space",
            indefinite="a large public green space",
            label="Access to a large public green space",
            short_label="Large and green",
            group=Group.OPEN_SPACE,
            order=3,
            summary="A green public open space of at least 1 hectare within a 500 m walk.",
        ),
    ),
    Destination(
        key="pt_gtfs_any",
        type_slug="pt_stop",
        predicate_kind="all",
        published=False,
        access=Access(
            phrase="transit stop (GTFS)",
            noun="timetabled public transport stop",
            indefinite="a timetabled public transport stop",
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
            noun="stop with public transport every 30 minutes or better",
            indefinite="a stop with public transport every 30 minutes or better",
            label="Public transport every 30 minutes or better",
            short_label="Every 30 minutes or better",
            group=Group.PUBLIC_TRANSPORT,
            order=3,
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
            noun="stop with public transport every 20 minutes or better",
            indefinite="a stop with public transport every 20 minutes or better",
            label="Public transport every 20 minutes or better",
            short_label="Every 20 minutes or better",
            group=Group.PUBLIC_TRANSPORT,
            order=2,
            summary="A stop with service every 20 minutes or better, within a 500 m walk.",
        ),
    ),
    _poi(
        "restaurant",
        phrase="restaurant",
        noun="restaurant",
        indefinite="a restaurant",
        label="Access to a restaurant",
        short_label="Restaurant",
        group=Group.EATING_OUT,
        order=1,
        summary="A restaurant within a 500 m walk.",
    ),
    _poi(
        "cafe",
        phrase="cafe",
        noun="cafe",
        indefinite="a cafe",
        label="Access to a cafe",
        short_label="Cafe",
        group=Group.EATING_OUT,
        order=2,
        summary="A cafe within a 500 m walk.",
    ),
    _poi(
        "food_court",
        phrase="food court",
        noun="food court",
        indefinite="a food court",
        label="Access to a food court",
        short_label="Food court",
        group=Group.EATING_OUT,
        order=6,
        summary="A food court within a 500 m walk.",
    ),
    _poi(
        "fast_food",
        phrase="fast food outlet",
        noun="fast food outlet",
        indefinite="a fast food outlet",
        label="Access to a fast food outlet",
        short_label="Fast food",
        group=Group.EATING_OUT,
        order=3,
        summary="A fast food outlet within a 500 m walk.",
    ),
    _poi(
        "pub",
        phrase="pub",
        noun="pub",
        indefinite="a pub",
        label="Access to a pub",
        short_label="Pub",
        group=Group.EATING_OUT,
        order=5,
        summary="A pub within a 500 m walk.",
    ),
    _poi(
        "bar",
        phrase="bar",
        noun="bar",
        indefinite="a bar",
        label="Access to a bar",
        short_label="Bar",
        group=Group.EATING_OUT,
        order=4,
        summary="A bar within a 500 m walk.",
    ),
)

#: ``pt_any``'s words (``noun``, ``indefinite``): it is no destination of its own.
PT_ANY_NAMES = ("public transport stop", "a public transport stop")


def destination_names(key: str) -> tuple[str, str]:
    """``(noun, indefinite)`` of an access key, in English."""
    if key == "pt_any":
        return PT_ANY_NAMES
    if key == "daily_needs":
        # The three walks it is the longest of, in the order of their keys.
        parts = [destination_names(k) for k in ("fresh_food_market", "convenience")]
        parts.append(PT_ANY_NAMES)
        return (
            ", ".join(n for n, _ in parts[:-1]) + " and " + parts[-1][0],
            ", ".join(i for _, i in parts[:-1]) + " and " + parts[-1][1],
        )
    access = next(d.access for d in DESTINATIONS if d.key == key)
    return access.noun, access.indefinite


#: The routed destinations, in registry order.
ROUTED: tuple[Destination, ...] = DESTINATIONS

__all__ = [
    "DESTINATIONS",
    "ROUTED",
    "Access",
    "Destination",
    "access_share_slug",
    "destination_names",
    "distance_slug",
    "grid_access_slug",
    "score_slug",
]
