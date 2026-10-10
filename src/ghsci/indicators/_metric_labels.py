"""Portal copy for published metrics — the one editorial artifact in the catalog.

Everything the registry can compute stays computed: which slugs form a family, at
which grains, in what order, and whether a family is published at all. None of
that is here. What *is* here cannot be derived from a spec:

- **the label.** ``IndicatorSpec.name`` names a *slug* and must keep doing so (the
  settings page edits slugs). A family label names a *concept*, and the concept's
  defining facts — the 500 m threshold, that "GTFS" means the city's published
  timetable, that daily living runs 0–3 — appear nowhere in the registry.
- **the summary.** Registry descriptions describe the *algorithm*, deliberately;
  they are the authoring contract, and most carry markup or internal identifiers.
- **the unit phrase.** ``unit`` is a free-form token with no vocabulary.
- **the topic.** Catalog ``category`` is an authoring taxonomy, not a reading one.

The vocabulary follows the reference tool's published data dictionary (see
``data_parity/…/output_data_dictionary.csv``), read once by hand — that file is one
city's output fixture, not a catalog, so reading it at runtime would recreate the
second-source-of-truth problem this table exists to avoid.

Copy rule: say **what a metric is**, not how it was computed or where the data came
from. A reader picking "Access to a convenience store" needs to know it means a shop
within a 500 m walk; that the number is a population-weighted mean of thresholded
network distances is method, and method is derived (:data:`BASIS_NOTES`).

Missing rows are caught by ``tests/unit/test_published_metrics.py``, which asserts
this table and the published families match *in both directions*. ``published_metrics()``
subscripts directly for the same reason — with the test in place, a ``.get()``
fallback would be an unreachable branch.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class MetricLabel(BaseModel):
    """Portal-facing copy for one published metric family."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    """Title in the picker and panel headers. Grain-neutral: the same metric is a
    map surface and a city figure, so a label naming either one is wrong half the
    time."""

    summary: str
    """What the metric IS, in one short sentence — never how it is computed or which
    dataset it came from. "A convenience store within a 500 m walk", not "the mean of
    binary access scores over sample points, from OpenStreetMap". Method belongs to
    :data:`BASIS_NOTES`, which derives it; provenance belongs to the run's lineage.

    It wraps in the picker rather than truncating, so the bound is the reader's
    attention, not the width of a row."""

    unit_label: str
    """What the number is, in words. Sits on the family rather than on the ``unit``
    token because the token does not determine the phrase: daily living and
    walkability are both ``index`` and mean different things."""

    grid_unit_label: str | None = None
    """Grain-specific phrase for the map-grid member where the family phrase
    would lie there: the access families' "% with access" is true of the
    region figure (share of residents) but not of a grid cell, whose value is
    a per-cell access score (binary 0/100 by default, continuous under the
    soft threshold). ``None`` = the family ``unit_label`` holds at every
    grain."""

    topic: str
    """Key into :data:`TOPICS`."""


TOPICS: tuple[tuple[str, str], ...] = (
    ("access", "Access to destinations"),
    ("walkability", "Walkability"),
    ("density", "Density and street connectivity"),
    ("city_profile", "City profile"),
)
"""Reading order for the picker, coarsest interest first. Tuple, not dict, because
the sequence *is* the display order — the backend sorts, so no frontend ranking
table has to agree with this one."""


GRAIN_LABELS: dict[str, str] = {
    "grid_cell": "Map grid",
    "region": "Whole city",
}
"""How each portal grain is named to a reader. The catalog's own words ("grid cell",
"region") describe storage; these describe what the user is looking at."""


BASIS_NOTES: dict[str, str] = {
    "per_person": "Averaged across the whole city, weighted by where people live.",
    "per_cell": "Averaged across the sample points inside each map square.",
    "per_square": "Averaged across the map squares of the city, each counted once however many people live in it.",
    # Grain-neutral on purpose: `direct` occurs at both grains (a map square's own
    # population density, and citywide area or intersection counts), so it must not
    # name either one.
    "direct": "Measured directly for this area, not averaged from smaller ones.",
}
"""How a figure was formed, keyed by the basis derived from a slug's declared inputs
(see ``metrics._basis``). Three sentences behind a closed enum — it does not grow
when the catalog does, which is why the basis is derived and only its wording lives
here. This is what lets the City summary state its method instead of a row count."""


METRIC_LABELS: dict[str, MetricLabel] = {
    # ── Access to destinations ────────────────────────────────────────────────
    "sp_access_fresh_food_market_score": MetricLabel(
        label="Access to a fresh food market",
        summary="A fresh food market or supermarket within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="access score (0–100)",
        topic="access",
    ),
    "sp_access_convenience_score": MetricLabel(
        label="Access to a convenience store",
        summary="A convenience store within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="access score (0–100)",
        topic="access",
    ),
    "sp_access_public_open_space_any_score": MetricLabel(
        label="Access to public open space",
        summary="A public open space of any size within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="access score (0–100)",
        topic="access",
    ),
    "sp_access_public_open_space_large_score": MetricLabel(
        label="Access to a large public open space",
        summary="A public open space larger than 1.5 hectares within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="access score (0–100)",
        topic="access",
    ),
    "sp_access_pt_any_score": MetricLabel(
        label="Access to any public transport",
        summary="Any public transport stop within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="access score (0–100)",
        topic="access",
    ),
    "sp_access_pt_osm_any_score": MetricLabel(
        label="Access to public transport (mapped stops)",
        summary="Any mapped public transport stop within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="access score (0–100)",
        topic="access",
    ),
    "sp_access_pt_gtfs_any_score": MetricLabel(
        label="Access to timetabled public transport",
        summary="A timetabled public transport stop within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="access score (0–100)",
        topic="access",
    ),
    "sp_access_pt_gtfs_freq_30_score": MetricLabel(
        label="Public transport every 30 minutes or better",
        summary="A stop with service every 30 minutes or better, within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="access score (0–100)",
        topic="access",
    ),
    "sp_access_pt_gtfs_freq_20_score": MetricLabel(
        label="Public transport every 20 minutes or better",
        summary="A stop with service every 20 minutes or better, within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="access score (0–100)",
        topic="access",
    ),
    "sp_daily_living_score": MetricLabel(
        label="Daily living amenities nearby",
        summary="How many of food, convenience and transport are within a 500 m walk.",
        unit_label="amenities nearby (0 to 3)",
        topic="access",
    ),
    "mean_daily_living": MetricLabel(
        label="Daily living amenities nearby, simple average",
        summary="The plain average over the city's map squares, whether or not anyone lives there.",
        unit_label="amenities nearby (0 to 3)",
        topic="access",
    ),
    # ── Walkability ───────────────────────────────────────────────────────────
    "sp_walkability_index": MetricLabel(
        label="Walkability",
        summary="Density, street connectivity and daily living combined. 0 is this city's average.",
        unit_label="relative score",
        topic="walkability",
    ),
    "mean_walkability": MetricLabel(
        label="Walkability, simple average",
        summary="The plain average over the city's map squares, whether or not anyone lives there.",
        unit_label="relative score",
        topic="walkability",
    ),
    "all_cities_walkability": MetricLabel(
        label="Walkability relative to 25 cities",
        summary="Density, street connectivity and daily living combined. 0 is the average of 25 cities worldwide.",
        unit_label="relative score",
        topic="walkability",
    ),
    "all_cities_walkability_above_median": MetricLabel(
        label="Walkability above the 25-city median",
        summary="Walkability higher than the median of 25 cities worldwide.",
        unit_label="% of people",
        grid_unit_label="above the median (100) or not (0)",
        topic="walkability",
    ),
    "local_nh_population_density_meets_threshold": MetricLabel(
        label="Dense enough for walking",
        summary="At least 5,700 people per km² nearby: dense enough to support walking for transport.",
        unit_label="% of people",
        grid_unit_label="meets the threshold (100) or not (0)",
        topic="walkability",
    ),
    "local_nh_intersection_density_meets_threshold": MetricLabel(
        label="Connected enough for walking",
        summary="At least 100 street intersections per km² nearby: enough to support walking for transport.",
        unit_label="% of people",
        grid_unit_label="meets the threshold (100) or not (0)",
        topic="walkability",
    ),
    # ── Density and street connectivity ───────────────────────────────────────
    "neighbourhood_population_density": MetricLabel(
        label="Neighbourhood population density",
        summary="People per km² in the surrounding walkable neighbourhood.",
        unit_label="people per km²",
        topic="density",
    ),
    "neighbourhood_intersection_density": MetricLabel(
        label="Neighbourhood street connectivity",
        summary="Street intersections per km² in the surrounding walkable neighbourhood.",
        unit_label="intersections per km²",
        topic="density",
    ),
    "mean_nh_pop_density": MetricLabel(
        label="Neighbourhood population density, simple average",
        summary="The plain average over the city's map squares, whether or not anyone lives there.",
        unit_label="people per km²",
        topic="density",
    ),
    "mean_nh_intersection_density": MetricLabel(
        label="Neighbourhood street connectivity, simple average",
        summary="The plain average over the city's map squares, whether or not anyone lives there.",
        unit_label="intersections per km²",
        topic="density",
    ),
    "population_density": MetricLabel(
        label="Population density",
        summary="People per km² in each place itself, not its surroundings.",
        unit_label="people per km²",
        topic="density",
    ),
    # ── City profile ──────────────────────────────────────────────────────────
    "region_population": MetricLabel(
        label="City population",
        summary="People living inside the study area.",
        unit_label="people",
        topic="city_profile",
    ),
    "region_area_sqkm": MetricLabel(
        label="City area",
        summary="Area of the study-area polygon, including any water inside it.",
        unit_label="km²",
        topic="city_profile",
    ),
    "intersection_count": MetricLabel(
        label="Street intersections",
        summary="Street intersections in the study area.",
        unit_label="intersections",
        topic="city_profile",
    ),
    "intersections_per_sqkm": MetricLabel(
        label="Street intersection density",
        summary="Street intersections per km² citywide.",
        unit_label="intersections per km²",
        topic="city_profile",
    ),
    "sample_point_count": MetricLabel(
        label="Analysis sample points",
        summary="Points the analysis measures from.",
        unit_label="sample points",
        topic="city_profile",
    ),
}


__all__ = ["BASIS_NOTES", "GRAIN_LABELS", "METRIC_LABELS", "TOPICS", "MetricLabel"]
