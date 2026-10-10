"""The data a spatial report is drawn from: one typed, language-free contract.

A ``ReportContext`` holds numbers, names and file references, never a phrase:
``ghsci.reports.view`` turns it into one language's text. It is built from a
published generation snapshot and the project's settings (the report phase),
or, for the parity harness, from legacy GHSCI's own results.

``SCHEMA_VERSION`` changes whenever the fields do; the committed JSON Schema
(``context.schema.json``) is checked against the model in CI.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ghsci.settings.reporting import ReportingConfig

SCHEMA_VERSION = 5

_CONFIG = ConfigDict(extra="forbid", frozen=True)


_BYTES = ConfigDict(
    extra="forbid", frozen=True, ser_json_bytes="base64", val_json_bytes="base64"
)


class ReportPicture(BaseModel):
    """A photograph (JPEG or PNG), carried in the context itself."""

    model_config = _BYTES

    image: bytes
    credit: str = ""
    description: str = ""


class ReportCitations(BaseModel):
    """The data sources the report cites, as printed (legacy's region config
    ``citation`` fields)."""

    model_config = _CONFIG

    population: str = ""
    boundaries: str = ""
    osm: str = ""


class ReportStats(BaseModel):
    """City-level shares printed in the text, in percent (0-100). None where
    the project has no value (printed as 0, as legacy does)."""

    model_config = _CONFIG

    walkability_above_median: float | None = None
    population_density_meets: float | None = None
    intersection_density_meets: float | None = None
    public_transport: float | None = None
    """Population near frequent transport (every 20 minutes or better), or near
    any stop when the project has no timetable (``public_transport_frequent``)."""
    public_transport_frequent: bool = True
    large_open_space: float | None = None
    population_density_threshold: float | None = None
    """The neighbourhood density that meets the walking target (people per
    km², 25-city reference), named in its sentence."""
    intersection_density_threshold: float | None = None
    """Likewise for street intersections per km²."""


AccessDestination = Literal[
    "food_market",
    "convenience_store",
    "any_public_open_space",
    "large_public_open_space",
    "public_transport_stop",
    "public_transport_with_regular_service",
]


class AccessBar(BaseModel):
    """One bar of the access profile: the share of the population within
    500 m of a destination, and the 25-city reference it is drawn against
    (percent, 0-100)."""

    model_config = _CONFIG

    destination: AccessDestination
    value: float | None
    """None where the project has no value: drawn as no bar, labelled "not
    evaluated"."""
    p25: float
    p50: float
    p75: float


class ReportBasemap(BaseModel):
    """A map's imagery, frozen (``ghsci.reports.basemap.freeze``): a JPEG of
    exactly the map's window, and its credit."""

    model_config = _BYTES

    jpeg: bytes
    attribution: str


MapName = Literal[
    "walkability",
    "population_density",
    "intersection_density",
    "public_transport",
    "public_open_space",
]


class ReportMap(BaseModel):
    """One of the report's maps: its cells as a text-free SVG
    (``figures.report_map``) and what its colour bar needs."""

    model_config = _CONFIG

    svg: str
    extent: tuple[float, float, float, float]
    """The window drawn, in the project's metres: the cells' bounds widened by
    10% on each side."""
    data_min: float
    data_max: float
    criteria: float | None = None
    """A threshold map's target (25-city reference), marked on its colour bar."""
    basemap: ReportBasemap | None = None
    """Greyscale imagery under the cells; none draws them on white."""


class ReportStudyRegion(BaseModel):
    """The study-region map: its layers as a text-free SVG
    (``figures.study_region_map``)."""

    model_config = _CONFIG

    svg: str
    extent: tuple[float, float, float, float]
    """The window drawn, in the project's metres."""
    width_m: float
    """The study region's width, which sizes the scale bar."""
    basemap: ReportBasemap | None = None
    """Colour imagery under the layers; none draws them on white."""


class ReportContext(BaseModel):
    """Everything the spatial report prints, except its phrases."""

    model_config = _CONFIG

    schema_version: int = SCHEMA_VERSION
    created_at: datetime
    """When the results were published: the PDF's date, and the year printed
    with the credits."""
    city_name: str
    """The project's name, the default city name in every language."""
    country_code: str | None = None
    year: int
    """The study's target year."""
    reporting: ReportingConfig
    authors: list[str] = []
    cover_image: ReportPicture | None = None
    introduction_image: ReportPicture | None = None
    population_name: str = ""
    """The population data set as the map captions name it."""
    citations: ReportCitations = ReportCitations()
    boundary_sources: list[str] = Field(default_factory=list)
    """Legend names of the boundary layers drawn on the study-region map:
    none, or the administrative then the urban boundary."""
    stats: ReportStats = ReportStats()
    study_region: ReportStudyRegion | None = None
    maps: dict[MapName, ReportMap] = Field(default_factory=dict)
    """The maps the project has; a missing one leaves its page without it."""
    access_profile: list[AccessBar] = Field(default_factory=list)
    """The six bars of the access profile, in legacy's order (food market,
    convenience store, any and large public open space, any and frequent
    public transport); empty draws no profile."""


__all__ = [
    "SCHEMA_VERSION",
    "AccessBar",
    "AccessDestination",
    "MapName",
    "ReportBasemap",
    "ReportMap",
    "ReportStudyRegion",
    "ReportCitations",
    "ReportContext",
    "ReportPicture",
    "ReportStats",
]
