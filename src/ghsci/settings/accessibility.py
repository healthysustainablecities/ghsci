"""Typed config sections for the OSM-derived accessibility pipeline.

These four sections replace the former untyped ``ProjectSources.*_overrides``
pass-through dicts (`sample_points_overrides`, `accessibility_overrides`,
`poi_overrides`, `open_space_overrides`) — they are real settings *in* the
process, not "overrides" of anything, mirroring the ``street_network`` section.

They configure the accessibility computation end-to-end:

- :class:`SamplePointsConfig` — where origins are sampled along the network
  (the ``origin_model`` *selector* lives on ``street_network``; these are the
  per-edge sampling knobs).
- :class:`PoiConfig` / :class:`OpenSpaceConfig` — how OSM is interpreted into
  destination categories (taxonomy overlays).
- :class:`AccessibilityConfig` — routing radius, density buffer, and scoring
  formula.

Each holds only *operator-facing* knobs. Resolver-owned plumbing
(``feature_type_id``, ``region_record_ref``, CRS pins, ``pop_attribute_key``,
``target_year``, ``origin_model``) is wired by the resolver, never configured
here. Defaults are byte-identical to the previous dict-default behaviour.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, PositiveFloat

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class SamplePointsConfig(BaseModel):
    """Origin sampling along the street network (Layer-B intent).

    Only applies under ``street_network.origin_model="street_sample_points"``;
    the ``grid`` origin model places one origin per grid-cell centroid and
    ignores these knobs."""

    model_config = _CONFIG

    interval_m: PositiveFloat = 30.0
    """Spacing between consecutive sample points along each network edge, in
    metres. Default 30 m matches GHSCI v0 + Higgs et al. 2019; values `<10`
    start producing coincident points within OSMnx's edge-resolution noise
    floor."""

    clip_to_grid_cells: bool = False
    """When ``True``, drop sample points that fall outside every grid cell.
    Required for legacy parity when paired with ``region_buffer_m``: the
    buffered network extends outside the urban polygon, and unclipped suburban
    sample points corrupt within-city z-scores."""


class PoiConfig(BaseModel):
    """Per-project redefinition of which OSM features count as destinations,
    without editing packaged taxonomies or code. Overlay files are
    fingerprinted, so a re-apply re-derives POIs whenever they change."""

    model_config = _CONFIG

    who_destinations_path: str | None = None
    """Path to a YAML file replacing the packaged WHO base destination
    taxonomy outright. ``None`` uses the packaged base."""

    layer2_overlay_path: str | None = None
    """Path to a YAML overlay that adds/replaces destination categories
    (id-keyed merge over the base, via the ``MatchExpression`` rule grammar).
    ``None`` applies no overlay."""

    id_presets_dir: str | None = None
    """Directory of vendored ``openstreetmap/id-tagging-schema`` presets for
    ``select_preset`` rules. ``None`` if no preset rules are used."""


class OpenSpaceConfig(BaseModel):
    """Per-project redefinition of public open space, without editing packaged
    cascades or code. The overlay is fingerprinted, so a re-apply re-derives
    open space whenever the definition changes."""

    model_config = _CONFIG

    base_taxonomy: Literal["v2", "legacy_v0"] = "v2"
    """Base open-space cascade: ``v2`` (modern, default) or ``legacy_v0``
    (legacy GHSCI v0 parity)."""

    overlay_path: str | None = None
    """Path to a YAML overlay over the base cascade — per-kind, per-stage rules
    (inclusion / hard-exclusion / public-access / water-subtraction /
    linear-filter / attributes / clustering). ``None`` applies no overlay."""


class AccessibilityConfig(BaseModel):
    """Routing radius, density buffer, and scoring formula for the
    accessibility loader (Layer-B intent)."""

    model_config = _CONFIG

    accessibility_distance_m: PositiveFloat = 1500.0
    """Nearest-destination Dijkstra search radius, in metres (default 1500 m).
    Family-1 access-score kernels apply their own binary threshold on top."""

    density_buffer_m: PositiveFloat = 1000.0
    """Family-2 network-density buffer radius, in metres (default 1000 m;
    legacy default also 1000 m)."""

    intersection_count_tolerance_m: PositiveFloat | None = None
    """Node-merge tolerance for intersection-density counting, in metres.
    ``None`` (default) counts raw graph nodes; set it (e.g. legacy 12 m) to
    de-duplicate clustered intersection nodes before counting."""

    density_formula: Literal["network_buffer_sum", "unique_cell_mean"] = (
        "network_buffer_sum"
    )
    """Family-2 density formula. ``network_buffer_sum`` (v2 default, modern):
    ``Σ(reachable_attribute) / (π · buffer_km²)``. ``unique_cell_mean`` (legacy
    GHSCI v0 parity): ``mean`` of reached cells' pre-computed densities. The two
    diverge by ~55% on Las Palmas — pick the one matching your target study."""
