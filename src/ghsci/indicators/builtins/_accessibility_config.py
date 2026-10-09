"""Accessibility producer configuration — destination categories + param models.

Pure data + Pydantic models, no I/O and no ``ProjectConfig`` import. Split out of
``accessibility.py`` so the destination table and the per-project parameter
schemas are separable from the Dijkstra/graph algorithm (``_accessibility_core``)
and the ``@indicator`` kernel layer (``accessibility``).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, PositiveFloat

# Curated-storage CRS invariant (v1): every ``curated.feature`` layer except
# ``sample_point`` and ``network`` is canonical EPSG:4326 (per
# 06_CANONICAL_DATA_MODEL.md + the CLAUDE.md CRS gotcha). The destination layers
# (poi / open_space / pt_stop) and grid_cell are therefore always read in 4326
# and reprojected into the network's metric CRS. The loader carried per-upstream
# CRS params to guard against divergent loader *output*; reading from curated
# storage instead, the invariant holds and the source CRS is fixed.
_CURATED_CRS = "EPSG:4326"

#: The sample-point attributes the producers read (a point's two edge
#: endpoints and its offsets along the edge). Every sample-point input declares
#: all of them, so a phase reads the points once, whoever asks first.
SAMPLE_POINT_KEYS = ("n1", "n2", "n1_distance", "n2_distance")


class _DestSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    producer_slug: str
    """``sp_distance_<destination>_m`` indicator slug."""

    name: str
    """Human label for the producer indicator."""

    type_slug: str
    """``feature_type.type_slug`` to filter on (poi / open_space / pt_stop)."""

    predicate_kind: str
    """How to filter the destination features:
    - ``"category"``: features with ``attributes_json[category_id] == criterion``
    - ``"area_ha_ge"``: features with ``attributes_json[area_ha] >= float(criterion)``
      (``>`` under a methodology with ``large_open_space_strict``)
    - ``"all"``: every feature of the given type_slug
    - ``"headway_le"``: features with ``attributes_json[headway_min]`` ≤ ``int(criterion)``
    """

    criterion: str
    """The argument to predicate_kind. ``""`` for ``"all"``."""

    dest_required: bool
    """Whether the destination feature type is guaranteed present after an
    ingest. ``poi`` / ``open_space`` always are (their loaders always run), and
    so is ``pt_stop`` for the GTFS distance producers: marking it **required**
    means a no-GTFS project (no ``pt_stop`` features) leaves the ``pt_gtfs_*``
    chain *not scheduled at all* — no null rows. The composite
    ``sp_access_pt_any_score`` keeps its ``pt_gtfs_any`` input optional, so it
    falls back to OSM-only when GTFS is absent (see ``composites.py``)."""


# Routing destinations for BOTH consumers: the fused grid slugs (all 8 rows)
# and the sample-point distance producers (5 rows — see
# ``accessibility._SP_DISTANCE_RETIRED`` for the three retired ones). The
# criteria + predicates are byte-identical to the former loader's
# DESTINATION_CATEGORIES so the ported Dijkstra produces identical distances.
DESTINATION_CATEGORIES: list[_DestSpec] = [
    _DestSpec(
        producer_slug="sp_distance_fresh_food_market_m",
        name="Distance to nearest fresh food market",
        type_slug="poi",
        predicate_kind="category",
        criterion="fresh_food_market",
        dest_required=True,
    ),
    _DestSpec(
        producer_slug="sp_distance_convenience_m",
        name="Distance to nearest convenience store",
        type_slug="poi",
        predicate_kind="category",
        criterion="convenience",
        dest_required=True,
    ),
    _DestSpec(
        producer_slug="sp_distance_public_transport_osm_m",
        name="Distance to nearest public transport (OSM)",
        type_slug="poi",
        predicate_kind="category",
        criterion="pt_any",
        dest_required=True,
    ),
    _DestSpec(
        producer_slug="sp_distance_public_open_space_any_m",
        name="Distance to nearest public open space (any size)",
        type_slug="open_space",
        predicate_kind="all",
        criterion="",
        dest_required=True,
    ),
    _DestSpec(
        producer_slug="sp_distance_public_open_space_large_m",
        name="Distance to nearest public open space (>=1.5 ha)",
        type_slug="open_space",
        predicate_kind="area_ha_ge",
        criterion="1.5",
        dest_required=True,
    ),
    _DestSpec(
        producer_slug="sp_distance_pt_stop_m",
        name="Distance to nearest transit stop (GTFS)",
        type_slug="pt_stop",
        predicate_kind="all",
        criterion="",
        dest_required=True,
    ),
    _DestSpec(
        producer_slug="sp_distance_pt_stop_headway_le_30_m",
        name="Distance to nearest transit stop (GTFS, headway <=30min)",
        type_slug="pt_stop",
        predicate_kind="headway_le",
        criterion="30",
        dest_required=True,
    ),
    _DestSpec(
        producer_slug="sp_distance_pt_stop_headway_le_20_m",
        name="Distance to nearest transit stop (GTFS, headway <=20min)",
        type_slug="pt_stop",
        predicate_kind="headway_le",
        criterion="20",
        dest_required=True,
    ),
]


class DistanceProducerParams(BaseModel):
    """Search radius for the nearest-destination Dijkstra (per-indicator, set via
    ``project_config.indicators.overrides[slug]``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    accessibility_distance_m: PositiveFloat = 1500.0
    """Maximum search radius for nearest-destination queries, in metres, bounding
    the walk to a destination's door as a whole (ghsci's own search; legacy GHSCI's
    ``accessibility_distance`` is 500 and bounds the network leg alone). The Family-1
    scorers apply their own threshold (``AccessScoreParams.threshold_m``) on top; this
    only bounds Dijkstra expansion. Under ``legacy_v4_16`` the methodology's
    ``destination_leg_cap_m`` replaces it."""

    sample_point_snap: Literal["nearest_node", "two_node_interpolation"] = (
        "two_node_interpolation"
    )
    """How each sample point's distance is derived from the per-node Dijkstra
    result. ``two_node_interpolation`` (**published GHSCI v0 parity**, the
    default, ``setup_sp.create_full_nodes``): use the sample point's two
    edge-endpoint nodes (``n1``/``n2``, stored by SamplePointLoader) and take
    ``min(dist(n1)+n1_distance, dist(n2)+n2_distance)`` — adding the along-edge
    offset the single-node snap drops. ``nearest_node`` (opt-in): snap the
    sample point to its single nearest network node and use that node's
    distance."""


class DensityProducerParams(BaseModel):
    """Network-buffer density knobs (per-indicator, set via
    ``project_config.indicators.overrides[slug]``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    density_buffer_m: PositiveFloat = 1000.0
    """Network-buffer radius for population + intersection density (metres;
    legacy + Higgs et al. 2019 default 1000 m)."""

    intersection_count_tolerance_m: PositiveFloat | None = 12.0
    """``12.0`` m (**published GHSCI v0**, the default — matches every legacy
    config template's ``network.intersection_tolerance``): the centroid points
    of ``ox.consolidate_intersections(..., tolerance=..., rebuild_graph=False,
    dead_ends=False)`` clusters (a buffer of this radius round each node, so
    nodes up to twice this apart merge), counted directly per grid cell (legacy
    ``ST_Contains`` semantics — never snapped to graph nodes). ``None``
    (opt-in): an intersection is any graph node with degree ≥ 3. Seeded from
    ``street_network.intersection_count_tolerance_m``; a per-slug
    ``indicators.overrides`` entry wins."""

    sample_point_snap: Literal["nearest_node", "two_node_interpolation"] = (
        "two_node_interpolation"
    )
    """How each sample point's density is derived from the per-node values.
    ``two_node_interpolation`` (**published GHSCI v0 parity**, the default,
    ``setup_sp.process_distant_nodes``): proximity-weighted mean of the sample
    point's two edge-endpoint nodes, weight ``wᵢ = 1 −
    offsetᵢ/(offset1+offset2)``. ``nearest_node`` (opt-in): use the single
    nearest node's density."""


# (slug, name, attribute_kind, unit) for the 2 density producers.
_DENSITY_PRODUCERS: tuple[tuple[str, str, str, str], ...] = (
    (
        "sp_local_nh_avg_pop_density",
        "Sample-point local neighbourhood average population density",
        "population",
        "people_per_km2",
    ),
    (
        "sp_local_nh_avg_intersection_density",
        "Sample-point local neighbourhood average intersection density",
        "intersection",
        "intersections_per_km2",
    ),
)


__all__ = [
    "DESTINATION_CATEGORIES",
    "DensityProducerParams",
    "DistanceProducerParams",
]
