"""Editorial metadata type and shared presentation vocabulary.

Family-specific copy is declared once on an IndicatorSpec via publication;
metrics.metric_publications derives the family projection. Labels, summaries and
unit phrases are authored information, not inferred from technical slugs.

:class:`Topic` is the one grouping vocabulary: an indicator's ``category`` is a
topic, and everything that groups indicators (the catalog, the run timeline,
Settings, the metric picker, Compare) groups by it. A published metric's topic is
its publication owner's category, so no second field can disagree with it.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Topic(StrEnum):
    """The reading groups, in display order (coarsest interest first), each with its
    English heading; ``api/vocabulary`` translates the headings (``topic.<key>``).

    The member order *is* the display order: the backend sorts by it, so no
    frontend ranking table has to agree with it."""

    label: str

    def __new__(cls, key: str, label: str) -> Topic:
        member = str.__new__(cls, key)
        member._value_ = key
        member.label = label
        return member

    ACCESS = "access", "Access to destinations"
    WALKABILITY = "walkability", "Walkability"
    DENSITY = "density", "Density and street connectivity"
    CITY_PROFILE = "city_profile", "City profile"
    GREEN_SPACE = "green_space", "Green space"
    URBAN_HEAT = "urban_heat", "Urban heat"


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
    # Urban heat's maps. Its step works on legacy's grid, 1 km squares (100 m for a
    # region under 25 km²), so about a hundred map squares share a value.
    # A city share beside a distance map whose grid support differs from the share's.
    "mixed_support": "The map shows the walking distance from one representative point of each map square; the city share is averaged over sample points, so the two use different points.",
    "per_km_square": "Measured on the heat method's grid: 1 km squares, 100 m under 25 km², so neighbouring map squares can share a value.",
}
"""How a figure was formed, keyed by the basis derived from a slug's declared inputs
(see ``metrics._basis``). A few sentences behind a closed enum — it does not grow
when the catalog does, which is why the basis is derived and only its wording lives
here. This is what lets the City summary state its method instead of a row count."""


__all__ = ["BASIS_NOTES", "GRAIN_LABELS", "MetricLabel", "Topic"]
