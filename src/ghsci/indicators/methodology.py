"""Methodology versioning: one project switch, one frozen policy object.

The independent review requires several science-changing fixes (symmetric
connectors, offset unit scaling, component retention, edge-intersection
truncation, junction dedup, GTFS service-coverage gating, entrance-first
open-space access, all-origins grid support). Each changes published numbers,
so none may land as a silent behavior change. They all hang off ONE
project-level switch — ``ProjectConfig.methodology`` — resolved here into a
frozen ``MethodologyPolicy`` whose per-behavior fields kernels and loaders
branch on. Nothing branches on the version string twice.

Version identity flows into every result set through ``parameters_json``:
``IndicatorWorker`` merges ``{"methodology": <version>}`` into the validated
params AFTER model validation (indicator param models are ``extra="forbid"``)
and ONLY for non-default versions — so ``legacy_v0`` result sets, params,
hashes and fingerprints stay byte-identical to the pre-versioning era, and the
ABSENCE of the key means ``legacy_v0`` by definition. A methodology change
therefore mints new result sets and supersedes old ones through the existing
status machinery; no schema change, no new lineage table.

``legacy_v0`` is frozen: it reproduces the pre-review pipeline exactly, except
for the ADR 0021 point and share rules, and is pinned by parity fixtures. ``v1`` fields are switched on by their own PRs; a field
listed here before its implementing PR lands simply has no reader yet.

``legacy_v4_16`` reproduces legacy GHSCI (``global-indicators`` 4.16, main @
08f9614e), rule by rule, bit for bit except that a value outside a declared bound by
at most 1e-9 × max(1, |bound|) is stored at the bound (``snap_to_bounds``, ADR 0021
decision 6). It starts as ``legacy_v0`` and each step of the parity
plan switches one rule here once it reproduces legacy's reference run; it is
frozen when every legacy indicator does. Until then a field equal to
``legacy_v0``'s has not been aligned yet, which is not the same as checked.

Because the rules under that one name move, the name does not identify them.
Every result set also records :func:`methodology_identity`: the SHA-256 of the
whole policy (``legacy_v0`` included) and, for ``legacy_v4_16``, a sub-version
counting its aligned rules ("25 of 38 aligned"). It is stamped in the result
set's ``lineage_json``, never in ``parameters_json``, so it identifies a result
without moving any hash or fingerprint.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from typing import Any, Literal
from uuid import UUID

from ghsci._hashing import canonical_digest
from ghsci.storage.ids import IndicatorResultSetId

MethodologyVersion = Literal["legacy_v0", "v1", "legacy_v4_16"]

#: The version whose result sets carry NO ``methodology`` key (byte-identical
#: to the pre-versioning era). Only non-default versions are stamped.
#:
#: **This is not the product default, and it never moves.** It is a statement
#: about history: an absent key means ``legacy_v0`` by definition, so
#: re-pointing this at ``v1`` would reinterpret every result set ever written
#: under v0 as a v1 result, and would stop stamping the version onto the rows
#: that actually need it. What a NEW project computes is
#: ``ProjectConfig.methodology``'s default, which is free to move and is the
#: only one of the two that should. The invariant is pinned by
#: ``test_the_stamping_sentinel_is_not_the_product_default``.
DEFAULT_METHODOLOGY: MethodologyVersion = "legacy_v0"


@dataclass(frozen=True)
class MethodologyPolicy:
    """Per-behavior science switches, resolved once from the version string."""

    version: MethodologyVersion
    connector_charging: bool
    """Charge the perpendicular origin/destination connector symmetrically."""
    offset_unit_scaling: bool
    """Scale planar along-edge offsets into the geodesic edge-weight metric."""
    max_snap_m: float | None
    """Cap on connector snap distance; beyond it, explicit low-confidence
    states instead of silent teleporting. ``None`` = unbounded (v0)."""
    component_min_nodes: int | None
    """Retain every weak component with at least this many nodes at the final
    network stage. ``None`` = largest-component-only (v0)."""
    edge_intersection_truncation: bool
    """AOI truncation keeps edges whose GEOMETRY intersects the region (with
    boundary nodes) instead of requiring both endpoints inside."""
    dedup_junctions: bool
    """Drop geometrically-coincident junction sample points."""
    gtfs_coverage_gate: float | None
    """Minimum served-days/requested-days fraction for a stop to satisfy
    headway predicates. ``None`` = served-dates-only mean (v0). Under a gate, a stop
    whose coverage was not measured (``coverage_unmeasured``: one analysed day, see
    ``gtfs_coverage_model``) does not satisfy them."""
    entrance_first: bool
    """Open-space access via entrance hierarchy (crossings → mapped entrances
    → flagged boundary fallback) instead of flat boundary sampling."""
    all_origin_grid: bool
    """Grid accessibility from ALL on-network street-sample origins with
    explicit cell aggregation, instead of one representative point per cell."""
    open_space_entry_interval_m: float
    """Spacing of pseudo entry points along an open-space boundary, and of the
    samples taken along an edge that runs ALONG that boundary.

    The published method generates one every 20 m (legacy ``_06``:
    ``ST_LineInterpolatePoint`` over ``ST_ExteriorRing`` at fractions
    ``0, 20/length, …``). Named here rather than buried in the kernel because
    it is a methodology parameter, not an implementation detail: it sets how
    finely a park's perimeter is resolved, and the literature is explicit that
    the distance threshold and the destination model matter more to the answer
    than most other choices."""
    open_space_network_gate_m: float
    """How far from a street an open-space boundary point may be and still
    count as a usable entrance.

    The published method uses 30 m (legacy ``_06``:
    ``ST_DWithin(n.geom, l.geom, 30)``, whence ``aos_public_*_nodes_30m_line``).
    This tolerance is doing real work and is easy to mistake for slop: a road
    CENTRELINE never coincides with a park boundary — carriageway width,
    footway offset and digitisation put metres between them — so a strict
    geometric test would find a park with a road along its whole frontage
    unreachable. 30 m is the published allowance for that gap.

    Raise it where boundaries are drawn loosely, lower it where the data are
    precise and a stricter entrance model is wanted."""
    population_border_cells: Literal["share", "whole"]
    """How a grid cell cut by an area's boundary counts toward that area's
    population. It governs exactly:

    - the region's population and density (``region_population``,
      ``pop_per_sqkm``): ``"share"`` counts the share of the cell's people that
      lives inside the region (its ``analysis_region_overlap_fraction``);
      ``"whole"`` counts all of them, as legacy GHSCI's "Population estimate" sums
      every cell that touches the region (``_04``). That also counts the border
      cells' people who live outside the region (1.1 % more in Las Palmas) and
      grows with the cell size, so it is the legacy-parity rule only
      (``docs/architecture/METHODOLOGY_DECISIONS.md``, "A region's population
      counts its border cells by share");
    - the regional population-weighted means (``pop_pct_*``, ``pop_walkability``,
      ...): a cell that has a value weighs all its people under ``"whole"``
      (legacy's ``pop_est``) and only the share inside the region under
      ``"share"``;
    - the custom-area share source: stored shares under ``"share"``, the planar
      overlap under ``"whole"``;
    - whether the custom-areas loader stores shares at all (``"share"`` only)."""
    grid_point_ownership: Literal["one_owner", "legacy_predicates"]
    """How a destination or intersection on the edge two grid cells share is
    counted: ``one_owner`` — in one cell, by the seeded draw (ADR 0021);
    ``legacy_predicates`` — legacy GHSCI's ``ST_Intersects`` for destinations
    (every touching cell) and ``ST_Contains`` for intersections (neither cell)."""
    population_density_integer: bool
    """Report the region's population density (``pop_per_sqkm``) as a whole number,
    rounded half to even, as legacy GHSCI stores "Population per sqkm" in an
    integer column (``_04``). Legacy parity only: the rounding is a storage
    artefact, not a measurement."""
    network_construction: Literal["bidirectional", "legacy_directed_fold"]
    """How the street network is built from OSM.

    ``"bidirectional"`` is ghsci's own build: every street is stored as two
    directed edges. ``"legacy_directed_fold"`` replays legacy GHSCI's (``_03``):
    build the directed graph (one-ways and roundabouts respected), then fold it
    with networkx's ``to_undirected()`` into one edge per street. Where two arcs
    land on one key the arc visited last wins, attribute by attribute, which fixes
    the direction a street's geometry is stored in; sample points start at an
    edge's first vertex, so that direction decides where they sit. When the two
    arcs on a key belong to different streets that join the same pair of
    intersections (50 pairs in Las Palmas), the fold keeps one edge and the other
    street is lost. Legacy parity only.

    Read by the resolver, which asks the network loader for the fold
    (``NetworkLoaderParams.legacy_fold``); ``legacy_v4_16`` sets it."""
    network_dangle_prune_fraction: float | None
    """Drop dead-end edges shorter than this fraction of the sample-point
    interval, in one pass over the folded network (legacy ``_03``:
    ``prune_short_dangles``, half the interval, 15 m at the default 30 m).
    ``None`` = no pruning. Only meaningful with ``network_construction``
    ``"legacy_directed_fold"``.

    Read by the resolver, which multiplies it by the sample interval for the
    loader's ``legacy_fold``; ``legacy_v4_16`` sets it to 0.5."""
    intersection_candidates: Literal["stored_street_count", "recounted_degree"]
    """Which network nodes can become intersection points (before the 12 m
    consolidation). ``"stored_street_count"`` keeps nodes whose stored OSMnx
    ``street_count`` is above 1. ``"recounted_degree"`` recounts each node's
    undirected degree on the folded, pruned network and keeps degree 2 and up,
    as legacy's ``_03`` does; the stored count was made on the directed graph
    before the fold and the pruning. Legacy parity only.

    Read by the intersection density producer and the region intersection
    covariates (``accessibility._candidate_degrees``); ``legacy_v4_16`` sets it."""
    region_buffer_quad_segs: int
    """Segments per quarter circle of the rounded corners of the buffer drawn
    around the study region, from which the network, the destinations and the
    grid cells are acquired. ghsci draws 16 (shapely's default); PostGIS's
    ``ST_Buffer``, which legacy GHSCI used (``_01``), draws 8. The two polygons
    differ by 0.12 % of their area in Las Palmas, and the 16-segment one reaches
    network nodes at its edge that legacy never had. Legacy parity only."""
    origin_excluded_highways: tuple[str, ...]
    """OSM ``highway`` values on which no pedestrian sample point is placed.

    Legacy GHSCI leaves motorway-class roads without origins: ``_07`` drops every
    sample point whose edge has ``highway`` exactly ``trunk`` or ``trunk_link``
    (a street OSM tags with several values, say ``["trunk", "residential"]``, is
    kept, since the test is on the whole value). ``()`` places points on every
    street. Needs the network's ``highway`` column, which the network loader
    writes under ``network_construction`` ``"legacy_directed_fold"``; the sample
    point loader refuses to run without it when this is not empty. Legacy parity
    only: people do not walk the roadway of a trunk road, but they cross it and
    live beside it, and a footway mapped as a separate way is already a street of
    its own.

    Read by the resolver, which hands it to the sample point loader as
    ``exclude_highways``; ``legacy_v4_16`` sets it to ``("trunk", "trunk_link")``."""
    origin_integer_offsets: bool
    """Round each sample point's distances to its two end nodes (``n1_distance``,
    ``n2_distance``, which the access distances start from) to whole metres, as
    legacy GHSCI stores them in integer columns (``_07``: ``ST_Length(...)::int``).
    With ``False`` they are the distances along the street as they come. Rounding
    is half to even (PostgreSQL ``::int`` on a double). Legacy parity only: it
    shifts a point's access distance by up to 1 m, which matters only for a
    destination right at a threshold. Not reproduced: on a street that starts and
    ends at one node (a loop) legacy locates that node at the start or at the end of
    the line according to nanometre differences between its tables, so a point on a
    loop can have a different distance there (76 of Las Palmas's 26,743 origins).

    Read by the resolver, which hands it to the sample point loader as
    ``integer_offsets``; ``legacy_v4_16`` sets it."""
    origin_open_space_surface: Literal["public", "all_areas"]
    """Which open space keeps sample points out, when the project excludes them from
    open space (``sample_points.exclude_open_space``).

    ``"public"`` is the public open space ghsci already derives (the destinations of
    the access indicators). ``"all_areas"`` is every Area of Open Space legacy GHSCI
    builds (``_06`` ``open_space_areas``), public or not: private gardens, sports
    grounds and the like. Legacy keeps origins out of all of them (``_07``:
    ``DELETE ... USING open_space_areas ... ST_Intersects``), not only the public
    ones. In Las Palmas the non-public areas add 1.55 km2 to the 2.08 km2 of public
    ones. Legacy parity only.

    Read by the resolver, which hands it to the sample point loader as
    ``open_space_surface``; ``legacy_v4_16`` sets it to ``"all_areas"``."""
    snap_to_self_loops: bool
    """Whether the edge index that snaps destinations (and gates open-space entry
    points within 30 m of a street) includes streets that start and end at one
    node (loops, such as a cul-de-sac circle).

    ghsci's index leaves them out, so a destination whose nearest street is a loop
    snaps to the next nearest street instead. Legacy GHSCI's snap
    (``ghsci.add_nearest_node_associations``: ``ORDER BY e.geom <-> point LIMIT 1``)
    and its entry gate (``_06``: ``ST_DWithin(n.geom, l.geom, 30)``) run over every
    edge, loops included. A snap onto a loop has both ends at the same node, so the
    destination is as far from it as the shorter way round the loop. Legacy parity
    only; in Las Palmas 30 of the 9,921 open-space entry points snap onto a loop.

    Read by the routing preparation of the access indicators;
    ``legacy_v4_16`` sets it."""
    destination_leg_cap_m: float | None
    """How far, and how exactly, the nearest-destination search reaches.

    ``None`` is ghsci's own search: one multi-source search whose radius
    (``accessibility_distance_m``, 1500 m) bounds the walk to the destination's door
    as a whole, the along-street offset included, and distances are not rounded.

    A number is legacy GHSCI's model (``_11`` / ``setup_sp``, the pgRouting engine
    and its in-memory twin), and the number is its ``accessibility_distance``, 500:
    - the cap bounds the walk along the NETWORK from the destination's end node,
      inclusive, and the along-street offset is added afterwards, so a distance can
      exceed the cap by up to the offset, and a destination whose network leg is just
      over the cap is not reachable even when its total would be shorter than another;
    - the offset is a whole number of metres (legacy stores ``ST_Length(...)::int``),
      rounded half to even;
    - the distance at each node is rounded to whole metres, half to even
      (``round(nodes_poi_dist, 0)``), so every distance built from it is a whole number.

    Each destination end node is searched on its own (as legacy does), which costs
    time in proportion to seeds times network nodes: fine for a city, slow for a metro.
    Legacy parity only.

    Read by the nearest-destination search (``nearest_destination_distances``);
    ``legacy_v4_16`` sets it to 500."""
    destination_osm_model: Literal["ghsci", "legacy"]
    """How a destination (a shop, a transit stop, a restaurant) is made from an OSM
    element.

    ``"ghsci"``: a node as it is; a way or relation as a point on its surface, clipped
    to the study area, one per element, whatever its geometry (a platform drawn as a
    line included). ``"legacy"``: as legacy GHSCI's osm2pgsql import presents OSM to
    ``_05``: only nodes and areas; an area split into its outer rings, one destination
    per ring, each at the CENTROID of the whole ring in the project's metric CRS; and a
    ``supermarket`` tag never seen (osm2pgsql does not import it). In Las Palmas this is
    105 polygon destinations moved by a median of 1.9 m and up to 127 m (89 of them by
    more than 5 mm), one line dropped and one two-part terminal split in two. Legacy
    parity only.

    The same model makes the areas of open space: a multipolygon is one polygon per
    outer ring with its own flags, the tags osm2pgsql leaves empty (``playground``,
    ``golf``, ``river``, ...) are never seen, the minimum bounding circle behind
    roundness and diameter is PostGIS's 192-sided polygon, and a polygon the exclusion
    mask cut into several parts is lost from the areas. Each polygon's exterior ring
    is ordered as osm2pgsql orders it (counter-clockwise from its westernmost vertex)
    and the mask is subtracted only from polygons that truly intersect it, so the 20 m
    entry points of an area begin where legacy's begin.

    Read by the resolver, which hands it to the POI and open-space loaders as
    ``osm_model``; ``legacy_v4_16`` sets it to ``"legacy"``."""
    large_open_space_strict: bool
    """Whether an area of open space counts as large only when it is MORE than
    1.5 ha of public open space (legacy's ``a.aos_ha_public > 1.5``) rather than at
    least that. Legacy parity only: it moves an area of exactly 1.5 ha, and Las
    Palmas has none.

    Read by the destination predicate (``_matches_predicate``);
    ``legacy_v4_16`` sets it."""
    gtfs_headway_model: Literal["gtfs_kit", "legacy", "legacy_corrected"]
    """How a transit stop's headway (the minutes between its services) is worked out.

    ``"gtfs_kit"``: the mean gap between its consecutive departures in the window, over
    the analysis dates; a stop with one departure has none, and the window includes its
    end. ``"legacy"``: legacy GHSCI's counter (``_gtfs_utils.get_hlc_stop_frequency``):
    per direction, mode and service date, ``round(window_minutes / departures)`` (half to
    even) over the departures in ``[start, end)`` compared as text, averaged over the
    dates the stop is served, the lower direction and mode kept; a stop with one
    departure has the whole window; only the ten standard route types count; a trip with
    no direction is a direction of its own; and a ``frequencies.txt`` entry replaces the
    count. In Las Palmas this moves 825 of 837 stop headways (median -0.21 min, up to
    150 min) and the sets of stops within 30 and 20 minutes by 13 and 2.
    ``"legacy_corrected"``: that counter with two places where its rule depends on how the
    feed is written put right, and a third made visible: times are compared as seconds (as
    text, a feed that writes ``7:15:00`` loses every 07:00-09:59 departure: -24 % of the
    stops within 20 minutes on the Las Palmas feed with its hours unpadded), the last stop
    of a trip and a ``pickup_type`` of 1 are not departures, and a stop with a counted
    departure from a trip that has no ``direction_id`` is stored with ``split_directions``
    false (those trips are still one group, as in legacy, gtfs-kit and ArcGIS: pooled, a
    street's headway halves, +7 % of the stops within 20 minutes on Las Palmas with the
    field removed). The headway is still averaged over the dates a stop is served;
    ``gtfs_coverage_gate`` is what keeps a stop served one weekday in five out of the
    frequent sets. No methodology sets it yet.

    Read by the resolver, which hands it to the GTFS loader as ``headway_model``;
    ``legacy_v4_16`` sets it to ``"legacy"``."""
    gtfs_interpolate_stop_times: bool
    """Whether a stop a trip passes with blank times (GTFS allows them between
    timepoints) gets times interpolated linearly between the trip's timed stops, as
    gtfs-kit and ArcGIS do, when the project does not choose. ``False``: the stop has no
    departure and is left out of the layer (counted and logged). A choice the project
    makes (``interpolate_stop_times``) is used as made.

    Read by the resolver, which sets the GTFS loader's ``interpolate_stop_times`` when the
    first feed leaves it unset, and by the timetable check; ``v1`` sets it."""
    gtfs_extended_route_types: Literal["as_is", "base_mode"]
    """How a project's ``route_types`` filter reads an extended route type (100-1700,
    Google's HVT table, which Swiss and German feeds use). ``"as_is"``: as its own code,
    which no ``route_types`` value names, so the filter leaves it out. ``"base_mode"``:
    as its base mode (700 a bus, 900 a tram), as the Settings page shows it. Without a
    filter every route counts either way (legacy's ten modes aside).

    Read by the resolver, which hands it to the GTFS loader as ``extended_route_types``
    when the project filters by route type; ``v1`` sets ``"base_mode"``."""
    gtfs_default_time_window: tuple[str, str] | None
    """The ``(start, end)`` ``HH:MM:SS`` band a project's transit headways are measured in
    when the project does not choose a window of its own. ``None``: the loader's own
    default, the weekday AM peak (07:00-10:00). ``("07:00:00", "19:00:00")``: legacy GHSCI's
    ``GTFS_DEFAULTS['analysis_period']``, twelve hours, Monday to Friday. Only the DEFAULT
    moves: a window the project sets, in the editor or in its configuration, is used as set.

    Read by the resolver, which fills the GTFS loader's ``time_window`` from it when the
    first feed declares none, and by the editor, which opens its window picker on it;
    ``legacy_v4_16`` sets it to ``("07:00:00", "19:00:00")``."""
    gtfs_coverage_model: Literal["stop", "reported_service"]
    """How a transit stop's ``service_coverage``, the share of the analysed days with a
    departure in the window that ``gtfs_coverage_gate`` reads, is measured. ``"stop"``: in
    either direction, over the dates inside the calendar span of the routes the project's
    filters keep, and 1.0 on a single analysed day. ``"reported_service"``: in the direction
    whose headway is reported (the lowest), over the dates inside the whole timetable's
    calendar span, and not measured on a single analysed day (``coverage_unmeasured``); the
    number of days it is a share of is stored (``coverage_basis_days``). In Las Palmas,
    over the bundled example's 43 weekdays, no stop's coverage moves; on one day, the 448
    stops within 20 minutes that ``v1`` counted frequent are none.

    Read by the resolver, which hands it to the GTFS loader as ``coverage_model``; ``v1``
    sets ``"reported_service"``."""
    absent_category_score: Literal["zero", "nan"]
    """What a sample-point access score is for a category no sample point reaches.

    ``"zero"``: every origin scores 0, as an origin that cannot reach it does. ``"nan"``:
    legacy GHSCI's ``binary_access_score``, which returns the whole column as NaN when the
    category is unreachable for every origin (a city with no convenience store within
    500 m of any sample point). A composite then leaves that score out: the daily living
    score sums the scores that exist (pandas ``sum`` skips NaN) and the transit score is
    the larger of the two that exist. Las Palmas reaches every category, so nothing moves
    there. Legacy parity only.

    Read by ``_score_kernel`` and the daily living kernel; ``legacy_v4_16`` sets it to
    ``"nan"``."""
    grid_access_from_sample_points: bool
    """Where a grid cell's access score comes from.

    ``False``: ghsci's own grid access, routed from one representative point per cell
    (``legacy_v0``) or from every on-network sample point (``v1``). ``True``: legacy
    GHSCI's (``_12_aggregation``): the mean of the access scores of the sample points
    in the cell, times 100 (``groupby(grid_id).mean()`` then ``* 100`` for every
    ``pct_`` column), over the cells that hold at least one sample point. The scores
    are the sample-point scores themselves (same distance, same rule), the transit
    score is the mean of the per-point maximum of the two sources, and a category no
    sample point reaches has no value in any cell (``absent_category_score``). In Las
    Palmas the representative point gives 0 or 100 and moves 8 to 14 % of the cells
    that legacy has, by 3 to 5 percentage points on average. Legacy parity only.

    Read by the grid access kernels (``grid_accessibility``);
    ``legacy_v4_16`` sets it."""
    grid_cell_min_inside: float | None
    """The smallest share of a grid cell's PLANAR area (in the grid's own metric CRS)
    that must lie inside the study region for the cell to be analysed.

    ``None``: every cell that touches the region is analysed, and the cities' figures
    weight a border cell by its share. ``0.1``: legacy GHSCI's rule
    (``_12_aggregation``: ``HAVING SUM(ST_Area(ST_Intersection(cell, region))) /
    ST_Area(cell) >= 0.1``): a cell with less than a tenth inside carries no grid
    indicator, so it is in no regional figure either. The cell still counts in the
    region's population and area, which sum every cell that touches the region
    (``population_border_cells``). In Las Palmas 171 of the 4,142 cells that touch the
    region are under 10 % inside, 12 of them with sample points. The share is measured
    in the CRS the grid was built in: in another projection the same cell reads up to
    0.002 apart, enough to move a cell across the line.

    Read by the indicator worker, which drops those cells' rows from every grid-cell
    indicator, and by the resolver, which has the grid loader stamp
    ``analysis_region_planar_fraction`` on each cell; ``legacy_v4_16`` sets it to
    ``0.1``."""
    regional_mean_missing_cells: Literal["leave_out", "count_weight"]
    """What a grid cell with no value for an indicator does to the region's
    population-weighted mean of it.

    ``"leave_out"``: the cell is left out of the numerator and of the denominator, so
    the mean is over the people in the cells that have a value. ``"count_weight"``:
    legacy GHSCI's (``calc_cities_pop_pct_indicators``: ``(pop_est * value).sum() / N``
    with ``N = pop_est.sum()`` over every cell of the grid summary, and a NaN-only
    column giving NaN): the cell's people stay in the denominator, so the mean is over
    all the people of the grid, and a cell without a value counts as nobody who has the
    thing measured. Las Palmas has no such cell in the regional indicators, so nothing
    moves there; a city whose transit feed covers only part of it would. Legacy parity
    only.

    Read by the input resolver, which hands it to the weighted-mean aggregation
    (``aggregate_weighted_by_parent`` and its Python twin);
    ``legacy_v4_16`` sets it to ``"count_weight"``."""
    region_sample_points: Literal["inside", "analysed_cells"]
    """What the city's sample-point count counts (``urban_sample_point_count``).

    ``"inside"``: the sample points inside the analysis region's polygon.
    ``"analysed_cells"``: the sample points in the grid cells the analysis keeps, as legacy
    GHSCI sums them (``_12_aggregation``: ``gdf_grid['urban_sample_point_count'].sum()``
    over the grid summary, whose cells are the ones with a tenth of their area inside the
    region and a sample point): a point in a cell with less than a tenth inside, which the
    grid indicators leave out (``grid_cell_min_inside``), is not counted. Read from the
    stored ``grid_sample_point_count``; a project without it is counted as ``"inside"``.
    Legacy parity only."""
    region_intersections: Literal["inside", "touching_cells"]
    """What the city's intersection count counts, which is also what its intersection
    density divides (``intersection_count``, ``intersections_per_sqkm``).

    ``"inside"``: the consolidated intersection points inside the analysis region's polygon.
    ``"touching_cells"``: the points inside the grid cells that touch the region, counted
    whole, as legacy GHSCI sums them (``_04``: ``SUM(p.intersection_count)`` over the cells
    with ``ST_Intersects(u.geom, p.geom)``, each cell's count being ``st_contains``): a
    boundary cell brings the intersections in its part outside the region too, and a cell
    with less than a tenth of its area inside, which the grid indicators leave out
    (``grid_cell_min_inside``), still counts. Legacy parity only."""
    region_area: Literal["geodesic", "planar"]
    """What the analysis region's area is, which divides the region's population and
    intersection count into the city densities (``pop_per_sqkm``, ``intersections_per_sqkm``)
    and is reported as ``region_area_sqkm``.

    ``"geodesic"``: the area of the polygon on the WGS84 ellipsoid. ``"planar"``: the area in
    the project's metric CRS, as legacy GHSCI measures it (``_04``: ``ST_Area(geom) / 10^6``
    of the study region in the project CRS); the region loader measures it from the polygon
    it stores and stamps it, since a kernel does not know the CRS. In an equal-area CRS
    (EPSG:5635) the two differ by 6e-7 in Las Palmas; in a UTM zone by up to 0.1 %. A
    region stored in EPSG:4326 cannot give legacy's figure to the last digit when legacy
    built its polygon in the metric CRS: the round trip moves its edge by about a
    millimetre (5e-10 of Las Palmas' area). Legacy parity only."""
    cell_area: Literal["geodesic", "planar"]
    """What a grid cell's area is, which divides its population and its intersection
    count into the densities (``population_per_sqkm``, the neighbourhood densities of every
    sample point).

    ``"geodesic"``: the area of the cell's footprint on the WGS84 ellipsoid. ``"planar"``:
    the area in the CRS the grid was built in, as legacy GHSCI measures it
    (``_04``: ``ST_Area(geom) / 10^6``), which for a lattice of ``w`` by ``h`` metre cells is
    ``w * h / 10^6`` exactly. The two agree to a few parts in a billion in an equal-area
    CRS (EPSG:5635, which legacy names for Las Palmas) and differ by up to 0.1 % in a UTM
    zone, whose scale is not 1, so the same city reads denser or sparser by the choice. A
    geographic lattice has no planar area and keeps the geodesic one. Legacy parity only.

    Read by the grid loader, through the resolver, which has it stamp ``area_km2`` from the
    lattice; ``legacy_v4_16`` sets it to ``"planar"``."""
    cell_bounds: Literal["footprint", "lattice"]
    """The polygon a node, an intersection or a sample point is placed in a grid cell by.

    ``"footprint"``: the cell as stored, in EPSG:4326, reprojected into the network's CRS.
    The projection's round trip moves an edge by about 1.4 mm in EPSG:5635, so a node or
    an intersection within a millimetre of a cell edge can fall in the neighbour. ``"lattice"``:
    the cell's own box in the grid's CRS, ``c + col * a`` and ``f + row * e`` from the
    raster's transform exactly as GDAL writes a pixel's corners, which is bit for bit
    legacy's polygon (``population_100m_2025``, all 10,831 cells), so ``ST_Intersects`` and
    ``ST_Contains`` agree with legacy's. In Las Palmas two of 11,979 nodes sit within a
    millimetre of an edge, and they move the neighbourhood density of 17 nodes and 55
    sample points, and one sample point sits 1.75 mm inside its cell and was given the
    next one. A grid with no such transform (a fishnet, a canonical lattice, a
    geographic raster) keeps the footprint. Legacy parity only.

    Read by the grid loader, through the resolver, which has it stamp ``cell_bounds_m``,
    by the sample-point loader (a point's parent cell) and by the neighbourhood densities;
    ``legacy_v4_16`` sets it to ``"lattice"``."""


_POLICIES: dict[str, MethodologyPolicy] = {
    "legacy_v0": MethodologyPolicy(
        version="legacy_v0",
        connector_charging=False,
        offset_unit_scaling=False,
        max_snap_m=None,
        component_min_nodes=None,
        edge_intersection_truncation=False,
        dedup_junctions=False,
        gtfs_coverage_gate=None,
        entrance_first=False,
        all_origin_grid=False,
        open_space_entry_interval_m=20.0,
        open_space_network_gate_m=30.0,
        population_border_cells="share",
        grid_point_ownership="one_owner",
        population_density_integer=False,
        network_construction="bidirectional",
        network_dangle_prune_fraction=None,
        intersection_candidates="stored_street_count",
        region_buffer_quad_segs=16,
        origin_excluded_highways=(),
        origin_integer_offsets=False,
        origin_open_space_surface="public",
        snap_to_self_loops=False,
        destination_leg_cap_m=None,
        destination_osm_model="ghsci",
        large_open_space_strict=False,
        gtfs_headway_model="gtfs_kit",
        gtfs_interpolate_stop_times=False,
        gtfs_extended_route_types="as_is",
        gtfs_default_time_window=None,
        gtfs_coverage_model="stop",
        absent_category_score="zero",
        grid_access_from_sample_points=False,
        grid_cell_min_inside=None,
        regional_mean_missing_cells="leave_out",
        region_sample_points="inside",
        region_intersections="inside",
        region_area="geodesic",
        cell_area="geodesic",
        cell_bounds="footprint",
    ),
    "v1": MethodologyPolicy(
        version="v1",
        connector_charging=True,
        offset_unit_scaling=True,
        max_snap_m=500.0,
        component_min_nodes=20,
        edge_intersection_truncation=True,
        dedup_junctions=True,
        gtfs_coverage_gate=0.8,
        # OFF, deliberately, though the model is built and tested. The
        # published method has no entrance concept at all: it samples a park's
        # perimeter every 20 m and keeps the points within 30 m of a street,
        # and that 30 m is an allowance for the fact that a road CENTRELINE
        # never coincides with a park boundary. Inferring entrances from a
        # strict geometric intersection instead partly detects how the boundary
        # was digitised: Monaco's large-open-space figure fell 48.8 -> 23.9,
        # from the median of the published 25-city distribution to its bottom
        # quartile. Entrance-based access is the better model when you HAVE
        # entrance data; deriving it from road centrelines is not the same
        # thing. See docs/architecture/METHODOLOGY_DECISIONS.md.
        entrance_first=False,
        all_origin_grid=True,
        # Unchanged from the published method: v1 changes WHICH boundary points
        # count as entrances, not how finely the boundary is sampled or how far
        # a street may be. Moving these at the same time would make the two
        # effects impossible to separate in the comparison report.
        open_space_entry_interval_m=20.0,
        open_space_network_gate_m=30.0,
        population_border_cells="share",
        grid_point_ownership="one_owner",
        population_density_integer=False,
        network_construction="bidirectional",
        network_dangle_prune_fraction=None,
        intersection_candidates="stored_street_count",
        region_buffer_quad_segs=16,
        origin_excluded_highways=(),
        origin_integer_offsets=False,
        origin_open_space_surface="public",
        snap_to_self_loops=False,
        destination_leg_cap_m=None,
        destination_osm_model="ghsci",
        large_open_space_strict=False,
        gtfs_headway_model="gtfs_kit",
        gtfs_interpolate_stop_times=True,
        gtfs_extended_route_types="base_mode",
        gtfs_default_time_window=None,
        gtfs_coverage_model="reported_service",
        absent_category_score="zero",
        grid_access_from_sample_points=False,
        grid_cell_min_inside=None,
        regional_mean_missing_cells="leave_out",
        region_sample_points="inside",
        region_intersections="inside",
        region_area="geodesic",
        cell_area="geodesic",
        cell_bounds="footprint",
    ),
    # Legacy GHSCI 4.16, built from legacy_v0 one measured rule at a time (see the
    # module docstring). Aligned so far: the region's population counts border
    # cells whole, a point on the edge two grid cells share follows legacy's
    # predicates (every touching cell for a destination, neither for an
    # intersection), its density is a whole number, the study region's buffer is
    # drawn with PostGIS's 8 segments per quarter circle, and the street network is
    # built the way legacy built it (a directed read folded into one edge per
    # street, dead ends under half the sample interval dropped), and an
    # intersection is a node with at least two streets left after that. Origins
    # follow legacy's rules too: one point where several streets meet, none on
    # trunk roads, distances to the end nodes in whole metres, and none inside any
    # area of open space, public or not.
    "legacy_v4_16": MethodologyPolicy(
        version="legacy_v4_16",
        connector_charging=False,
        offset_unit_scaling=False,
        max_snap_m=None,
        component_min_nodes=None,
        edge_intersection_truncation=False,
        dedup_junctions=True,
        gtfs_coverage_gate=None,
        entrance_first=False,
        all_origin_grid=False,
        open_space_entry_interval_m=20.0,
        open_space_network_gate_m=30.0,
        population_border_cells="whole",
        grid_point_ownership="legacy_predicates",
        population_density_integer=True,
        network_construction="legacy_directed_fold",
        network_dangle_prune_fraction=0.5,
        intersection_candidates="recounted_degree",
        region_buffer_quad_segs=8,
        origin_excluded_highways=("trunk", "trunk_link"),
        origin_integer_offsets=True,
        origin_open_space_surface="all_areas",
        snap_to_self_loops=True,
        destination_leg_cap_m=500.0,
        destination_osm_model="legacy",
        large_open_space_strict=True,
        gtfs_headway_model="legacy",
        gtfs_interpolate_stop_times=False,
        gtfs_extended_route_types="as_is",
        gtfs_default_time_window=("07:00:00", "19:00:00"),
        gtfs_coverage_model="stop",
        absent_category_score="nan",
        grid_access_from_sample_points=True,
        grid_cell_min_inside=0.1,
        regional_mean_missing_cells="count_weight",
        region_sample_points="analysed_cells",
        region_intersections="touching_cells",
        region_area="planar",
        cell_area="planar",
        cell_bounds="lattice",
    ),
}


def resolve_methodology(version: str) -> MethodologyPolicy:
    """The frozen policy for ``version``, or raise naming the known ones."""
    try:
        return _POLICIES[version]
    except KeyError:
        raise ValueError(
            f"unknown methodology {version!r}; known versions are {sorted(_POLICIES)}"
        ) from None


#: A version built from another one rule at a time (module docstring), and its base.
_BUILT_FROM: dict[str, str] = {"legacy_v4_16": "legacy_v0"}

#: Every rule a policy sets: all its fields but ``version``.
_RULES = tuple(f.name for f in fields(MethodologyPolicy) if f.name != "version")


def policy_sha256(policy: MethodologyPolicy) -> str:
    """SHA-256 of every rule of ``policy`` and its version, as canonical JSON
    (sorted keys, so the order the fields are declared in does not count)."""
    return canonical_digest(asdict(policy))


def aligned_rules(policy: MethodologyPolicy) -> tuple[str, ...]:
    """The rules ``policy`` has switched away from the version it is built from,
    in declaration order: for ``legacy_v4_16``, the legacy rules aligned so far.
    Empty for a version not built that way."""
    base = _BUILT_FROM.get(policy.version)
    if base is None:
        return ()
    start = _POLICIES[base]
    return tuple(r for r in _RULES if getattr(policy, r) != getattr(start, r))


def methodology_identity(policy: MethodologyPolicy) -> dict[str, Any]:
    """What a result set records about the rules it was computed under.

    ``version`` and ``label`` name them; ``policy_sha256`` identifies them, since
    a version's rules can move under its name. A version built rule by rule also
    gets ``sub_version``, its count of aligned rules, and ``aligned``, that count
    out of every rule there is, which its ``label`` shows."""
    identity: dict[str, Any] = {
        "version": policy.version,
        "label": policy.version,
        "policy_sha256": policy_sha256(policy),
    }
    if policy.version in _BUILT_FROM:
        aligned = len(aligned_rules(policy))
        identity["sub_version"] = aligned
        identity["aligned"] = f"{aligned} of {len(_RULES)} aligned"
        identity["label"] = f"{policy.version} ({identity['aligned']})"
    return identity


def recorded_methodology(
    lineage_json: dict[str, Any] | None, parameters_json: dict[str, Any] | None
) -> dict[str, Any]:
    """The methodology a result set records it was computed under.

    A set computed before :func:`methodology_identity` was stamped names its
    version only (from its parameters, where an absent key means ``legacy_v0``)
    and has no digest: none is guessed from the policy as it is today, which may
    not be the one it ran under."""
    methodology = (lineage_json or {}).get("methodology")
    if isinstance(methodology, dict):
        return methodology
    version = (parameters_json or {}).get("methodology", DEFAULT_METHODOLOGY)
    return {"version": version, "label": version, "policy_sha256": None}


def result_set_methodology(
    result_set_id: str | UUID | None,
    result_set: Callable[[IndicatorResultSetId], Any],
) -> str | None:
    """The version of the methodology the result set ``result_set_id`` was computed
    with, as the set records it (:func:`recorded_methodology`; ``result_set(id)``
    reads it). None without a set: no run yet, so no claim."""
    if result_set_id is None:
        return None
    published = result_set(IndicatorResultSetId(UUID(str(result_set_id))))
    return str(
        recorded_methodology(published.lineage_json, published.parameters_json)[
            "version"
        ]
    )


__all__ = [
    "DEFAULT_METHODOLOGY",
    "MethodologyPolicy",
    "MethodologyVersion",
    "aligned_rules",
    "methodology_identity",
    "policy_sha256",
    "recorded_methodology",
    "resolve_methodology",
    "result_set_methodology",
]
