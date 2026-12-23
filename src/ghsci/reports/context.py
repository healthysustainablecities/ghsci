"""The data a spatial report is drawn from: one typed, language-free contract.

A ``ReportContext`` holds numbers, names and file references, never a phrase:
``ghsci.reports.view`` turns it into one language's text. It is built from a
published generation snapshot and the project's settings (the report phase),
or, for the parity harness, from legacy GHSCI's own results.

``SCHEMA_VERSION`` changes whenever the fields do; the committed JSON Schema
(``context.schema.json``) is checked against the model in CI.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ghsci.catalog.attribution import Credit
from ghsci.indicators.custom_area_terms import AreasShortfall
from ghsci.settings.reporting import ReportingConfig

SCHEMA_VERSION = 13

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
    imagery: str = ""
    """The published methods and satellite data behind the green space and urban
    heat pages; empty for a project with neither, which prints no such line."""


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
    public_transport_distances_m: list[int] = [500]
    """The walking distances the share was scored at, shortest first
    (``WalkRule.distances_m``), named in its sentence."""
    large_open_space: float | None = None
    large_open_space_distances_m: list[int] = [500]
    population_density_threshold: float | None = None
    """The neighbourhood density that meets the walking target (people per
    km²) in these results, named in its sentence."""
    population_density_threshold_published: bool = True
    """The threshold is the 25-city reference's, whose sentence may name the 80%
    probability of walking it was derived for."""
    intersection_density_threshold: float | None = None
    """Likewise for street intersections per km²."""
    intersection_density_threshold_published: bool = True
    green_cover: float | None = None
    green_space_access: float | None = None
    green_space_distances_m: list[int] = [500]
    heat_most_vulnerable: float | None = None
    hot_season_start: str = ""
    """ISO date; empty without urban heat."""
    hot_season_end: str = ""
    """ISO date, the season's last day."""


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
    ``distances_m`` of a destination, and the 25-city reference it is drawn against
    (percent, 0-100; always at 500 m)."""

    model_config = _CONFIG

    destination: AccessDestination
    value: float | None
    """None where the project has no value: drawn as no bar, labelled "not
    evaluated"."""
    p25: float
    p50: float
    p75: float
    distances_m: list[int] = [500]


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
    "green_cover",
    "green_space_access",
    "land_surface_temperature",
    "heat_vulnerability",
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
    breaks: tuple[float, ...] | None = None
    """The values its colour classes start at, but for the lowest; None on a
    continuous scale."""
    criteria: float | None = None
    """A threshold map's target, marked on its colour bar."""
    basemap: ReportBasemap | None = None
    """Greyscale imagery under the cells; none draws them on white."""
    by_areas: bool = False
    """The polygons are the project's custom areas, not grid cells
    (``figures.map_kind``)."""
    outlines_only: bool = False
    """The areas overlap and are drawn as outlines, without a colour bar
    (``figures.report_map``)."""


class ReportAreas(BaseModel):
    """The custom areas a report by areas draws its maps on, and how their
    residents compare with the city's."""

    model_config = _CONFIG

    count: int
    adds_up: bool
    """The areas' residents sum to the city's (``AreaTotals.adds_up``); false too while
    either total is unknown."""
    shortfall: AreasShortfall | None
    """Why the areas' residents do not sum to the city's (``AreaTotals.shortfall``); None
    when they do, and while either total is unknown."""
    areas_population: float | None
    """The sum of the areas' residents; None when an area has none."""
    region_population: float | None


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


class ReportMethod(BaseModel):
    """A methodology the report's results were computed under, as their result
    sets record it (``methodology_identity``)."""

    model_config = _CONFIG

    label: str
    """Its name, and for ``legacy_v4_16`` how many rules are aligned."""
    policy_sha256: str | None = None
    """The SHA-256 of its rules; None for results computed before it was
    recorded."""


class ReportTimetables(BaseModel):
    """The hours and days the timetables were measured in (the GTFS run's)."""

    model_config = _CONFIG

    start: str
    """``HH:MM``; past midnight in GTFS's notation (``25:30``)."""
    end: str
    days: list[int]
    """Days of the week, 0 for Monday."""


class ReportImagery(BaseModel):
    """The inputs of the green space and urban heat pages, as their runs recorded
    them. A field is None where the project has no such input."""

    model_config = _CONFIG

    green_year: int | None = None
    green_scenes: int | None = None
    """Sentinel-2 scenes in the annual composite."""
    hot_season: tuple[str, str] | None = None
    """ISO dates of the season's first and last day."""
    landsat_scenes: int | None = None
    sentinel2_scenes: int | None = None
    climate_zones: str | None = None
    """The local climate zone map's version, or "Earth Engine"."""
    age_structure: str | None = None
    """WorldPop's release and year, or "Earth Engine"."""
    deprivation: str | None = None
    """Where SHDI and IMR were read: "GRDI <version>" under ``legacy_open``, legacy's
    GUHVI assets on Earth Engine under ``legacy_ee``; None where ``legacy_open``'s
    deployment has no GRDI copy."""


class ReportAbout(BaseModel):
    """What the "About these figures" page states: how the figures were made,
    from what, at what grain, and who to credit for the data."""

    model_config = _CONFIG

    methods: list[ReportMethod] = Field(default_factory=list)
    software: list[str] = Field(default_factory=list)
    """The software versions the results were computed with (``code_version``)."""
    osm_replication: datetime | None = None
    """The OpenStreetMap replication time of the extract; None when it was not
    recorded."""
    timetables: ReportTimetables | None = None
    """None for a project without timetables."""
    population: str | None = None
    """The population product and release the grid was built from, and its
    year (``GHS-POP R2023A, 2025``); None when the raster is no product."""
    retrieved: dict[date, list[str]] = Field(default_factory=dict)
    """The data by the day it was fetched, earliest first; empty when the results
    have no record of it."""
    grain_m: float | None = None
    """The grid cell size in metres; None for the population raster's own pixels."""
    imagery: ReportImagery | None = None
    """None for a project with no green space or urban heat run."""
    credits: list[Credit] = Field(default_factory=list)
    """The data the figures were computed from (``catalog.attribution``)."""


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
    about: ReportAbout | None = None
    """The "About these figures" page, after legacy's twelve; None prints no
    such page (the parity harness's legacy results have nothing to state)."""
    areas: ReportAreas | None = None
    """The custom areas the maps are drawn on; None for a report by grid cells."""


__all__ = [
    "SCHEMA_VERSION",
    "AccessBar",
    "AccessDestination",
    "MapName",
    "ReportAbout",
    "ReportAreas",
    "ReportBasemap",
    "ReportMap",
    "ReportMethod",
    "ReportStudyRegion",
    "ReportCitations",
    "ReportContext",
    "ReportImagery",
    "ReportPicture",
    "ReportStats",
    "ReportTimetables",
]
