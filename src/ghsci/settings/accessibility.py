"""Typed config sections for the OSM-derived accessibility pipeline.

These sections replace the former untyped ``ProjectSources.*_overrides``
pass-through dicts (`sample_points_overrides`, `accessibility_overrides`,
`poi_overrides`) — they are real settings *in* the process, not "overrides" of
anything, mirroring the ``street_network`` section.

They configure the accessibility computation end-to-end:

- :class:`SamplePointsConfig` — where pedestrian walkability samples are placed
  (the ``pedestrian_sample_model`` selector lives on ``street_network``; these are the
  per-edge sampling knobs).
- :class:`PoiConfig` — how OSM is interpreted into POI destination categories
  (taxonomy overlays). (Open space has a fixed legacy definition and takes no
  per-project taxonomy config — see ``loaders/builtins/open_space.py``.)

The accessibility *indicator* knobs (routing radius, density buffer,
sample-point snap, per-slug threshold tweaks) are per-indicator and live in
``ghsci.settings.indicators.IndicatorSettings`` (the ``project_config.indicators``
surface), validated against each indicator's parameter schema — with ONE
project-level exception: :class:`AccessScoresConfig` holds the one search limit of
every walk. ``SamplePointsConfig`` stays here because it configures the sample-point
*loader*, not an indicator.

Each holds only *operator-facing* knobs. Resolver-owned plumbing
(``feature_type_id``, ``region_record_ref``, CRS pins, ``pop_attribute_key``,
``target_year``, the internal sample model) is wired by the resolver, never configured
here.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat

from ghsci.settings.threshold import Threshold

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class AccessScoresConfig(BaseModel):
    """The settings all access indicators share."""

    model_config = _CONFIG

    search_limit_m: int = Field(default=2000, ge=500, le=3000)
    """How far, in metres, each sample point's walk to the nearest destination
    is searched (default 2,000 m, 500-3,000 m). Seeded as
    ``accessibility_distance_m`` into every indicator that declares it, so every
    access distance is stored out to this one limit and any threshold up to it
    can be scored. Under ``legacy_v4_16`` it is also the network leg cap. A
    per-slug ``indicators.overrides`` entry still wins."""


class SamplePointsConfig(BaseModel):
    """Specialised pedestrian sampling support (Layer-B intent).

    The per-edge knobs (``interval_m``, ``clip_to_grid_cells``,
    ``exclude_open_space``) apply only under
    ``street_network.pedestrian_sample_model="network"``; the ``grid`` model
    places one sample per grid cell and ignores them.
    ``origin_pop_threshold`` is not an edge knob: it filters pedestrian samples
    by their cell's population under both internal sample strategies. It has no
    effect on generic grid accessibility."""

    model_config = _CONFIG

    interval_m: PositiveFloat = 30.0
    """Spacing between consecutive sample points along each network edge, in
    metres. Default 30 m matches GHSCI v0 + Higgs et al. 2019; values `<10`
    start producing coincident points within OSMnx's edge-resolution noise
    floor."""

    clip_to_grid_cells: bool = False
    """When ``True``, drop sample points that fall outside every grid cell.
    Pair with ``region.buffer_m``: the buffered network extends outside the
    urban polygon, and unclipped suburban sample points corrupt within-city
    z-scores."""

    exclude_open_space: bool = False
    """When ``True``, drop sample points inside areas of open space (points on
    paths *through* parks are not residential origins). Legacy GHSCI v0 parity
    (``_07``'s ``DELETE … USING open_space_areas``); opt-in like the other legacy
    filters. Which open space it means is the methodology's: the public areas
    ghsci derives, or, under ``legacy_v4_16``, every area of open space as legacy
    builds them (not-public ones too)."""

    origin_pop_threshold: Threshold = Field(
        default=Threshold(),
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Drop pedestrian samples whose containing grid cell holds fewer than
    ``value`` people.

    **Off by default.** Accessibility is a property of a location, not of the
    people standing on it: whether a transit stop is within a 500 m walk of a
    street does not depend on how many residents that cell holds. Population
    belongs one step later, as the weight in the population-weighted aggregates,
    where an empty cell already contributes nothing. Sampling only where someone
    lives was GHSCI v0 parity plus compute economy, and it cost the measurement
    its meaning in exactly the places a planner asks about — the edge of the
    built-up area, a new development, a cell that is about to be housed.
    Measured on the Las Palmas example by running it both ways: turning the gate
    off took the cells carrying sample points from 4,471 to 5,090 of the study
    region's 6,758, so the gate had been costing 619 cells their measurement,
    leaving each with no value. (A first estimate
    put it at 1,345 by counting every cell with less than one resident; that
    over-counts, because about 726 of those contain no street to sample and no
    setting reaches them.)

    The published walkability contract needs it ON, so the packaged Las Palmas
    example opts in explicitly alongside the other v0 parity filters
    (``clip_to_grid_cells``, ``exclude_open_space``).
    Enable it on any project reproducing published GHSCI v0 numbers.

    ``on_missing`` controls origins with no population data (outside the grid,
    or a cell with no population): ``"drop"`` when enabled, set ``"keep"`` to
    include them. Advanced setting."""


class OpenSpaceConfig(BaseModel):
    """Operator-facing open-space knobs. NOTE: the open-space *definition*
    (which OSM features count, the public-access cascade) is fixed legacy and is
    deliberately NOT configurable — the former ``open_space_overrides`` taxonomy
    section was dropped for that reason. This section carries only the area
    *filter*, not the definition."""

    model_config = _CONFIG

    # Applied in the ingestion Filter phase; off by default (keep every detected
    # open space). The docstring is the Settings page's help text.
    threshold: Threshold = Field(
        default=Threshold(),
        title="Minimum public area",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Leaves out open spaces with less public area than this, in hectares."""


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

    conflation: Literal["evidence", "none"] = Field(
        default="none",
        json_schema_extra={"x-ui": {"advanced": True}},
    )
    """Duplicate handling for OSM destinations. ``none`` (default, as in legacy
    GHSCI) counts every matched OSM element raw. ``evidence`` merges only provable
    same-venue twins (node-inside-polygon with compatible names, exact name +
    identity signal, PTv2 platform↔stop_position pairs) and flags unproven suspects
    — spatial proximity alone never deletes a destination. Las Palmas: 1,123
    public transport destinations with ``evidence``, 1,170 with ``none``. Advanced
    setting."""
