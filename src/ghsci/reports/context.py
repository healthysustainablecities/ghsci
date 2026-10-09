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

from pydantic import BaseModel, ConfigDict, Field

from ghsci.settings.reporting import ReportingConfig

SCHEMA_VERSION = 1

_CONFIG = ConfigDict(extra="forbid", frozen=True)


class ReportPicture(BaseModel):
    """A photograph, as a file inside the report's compile root."""

    model_config = _CONFIG

    file: str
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


__all__ = [
    "SCHEMA_VERSION",
    "ReportCitations",
    "ReportContext",
    "ReportPicture",
    "ReportStats",
]
