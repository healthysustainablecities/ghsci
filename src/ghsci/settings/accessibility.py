"""Typed config sections for the OSM-derived accessibility pipeline.

These sections replace the former untyped ``ProjectSources.*_overrides``
pass-through dicts (`sample_points_overrides`, `accessibility_overrides`,
`poi_overrides`) — they are real settings *in* the process, not "overrides" of
anything, mirroring the ``street_network`` section.

They configure the accessibility computation end-to-end:

- :class:`SamplePointsConfig` — where origins are sampled along the network
  (the ``origin_model`` *selector* lives on ``street_network``; these are the
  per-edge sampling knobs).
- :class:`PoiConfig` — how OSM is interpreted into POI destination categories
  (taxonomy overlays). (Open space has a fixed legacy definition and takes no
  per-project taxonomy config — see ``loaders/builtins/open_space.py``.)

The accessibility *indicator* knobs (routing radius, density buffer/formula,
sample-point snap, access-score thresholds) are NOT here — they are per-indicator
and live in ``ghsci.settings.indicators.IndicatorSettings`` (the
``project_config.indicators`` surface), validated against each indicator's
parameter schema. ``SamplePointsConfig`` stays here because it configures the
sample-point *loader*, not an indicator.

Each holds only *operator-facing* knobs. Resolver-owned plumbing
(``feature_type_id``, ``region_record_ref``, CRS pins, ``pop_attribute_key``,
``target_year``, ``origin_model``) is wired by the resolver, never configured
here.
"""

from __future__ import annotations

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
    Required for legacy parity when paired with ``region.buffer_m``: the
    buffered network extends outside the urban polygon, and unclipped suburban
    sample points corrupt within-city z-scores."""

    dedup_coincident: bool = False
    """When ``True``, drop geometrically-coincident sample points (the duplicate
    points emitted where several edges share a start node). Legacy GHSCI v0
    parity (``_07``'s ``DELETE … st_equals``); opt-in so the modern default
    keeps every interpolated point."""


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
