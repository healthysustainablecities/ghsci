"""The project's report: which ones, in which languages, and the text only the
project can supply.

Mirrors the ``reporting:`` block of a legacy GHSCI region configuration
(``ES_Las_Palmas_2025.yml``): the narrative, the hero images, the DOI and the
draft marking. The phrases themselves are not here; they come from the shipped
message catalogue (``ghsci.i18n``). The authors are the project's
(``documentation.authors``).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ghsci.i18n import SHIPPED

_CONFIG = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class ReportImage(BaseModel):
    """A photograph shown in the report."""

    model_config = _CONFIG

    path: str
    """The uploaded image (``report_image`` upload profile: JPEG or PNG)."""
    credit: str = ""
    """Printed under the image, e.g. "Jane Doe, 2025"."""
    description: str = ""
    """What the image shows, read aloud by screen readers (its alternative text)."""


class ReportLanguage(BaseModel):
    """The project's own text in one language. Anything left out falls back to
    the catalogue's wording for that language, never to another language's text."""

    model_config = _CONFIG

    name: str | None = None
    """The city's name in this language. Default: the project name."""
    country: str | None = None
    """The country's name in this language. Default: the standard (CLDR) name of
    the project's country."""
    summary_spatial: str | None = None
    """The summary closing the spatial report: what the results mean for the city."""
    city_context: str | None = None
    """Location, history and topography, as relevant."""
    demographics_and_health_equity: str | None = None
    """Socio-economic characteristics, key health challenges and inequities."""
    environmental_disaster_context: str | None = None
    """Environmental hazards the city is likely to face in the next 5 to 10 years."""
    additional_context: str | None = None
    """Anything else that bears on reading the results; printed only when given."""


class BoundaryLayer(BaseModel):
    """A boundary drawn on the report's study-region map for context only. It
    never feeds the analysis."""

    model_config = _CONFIG

    path: str
    """The uploaded vector file (``region_boundary`` upload profile)."""
    where: str | None = None
    """An attribute filter selecting the feature(s), as for a region file."""
    source: str
    """A short name for the map legend, e.g. "GHS Urban Centre Database 2015"."""
    citation: str = ""
    """The full reference, printed with the report's citations."""


class ReportingConfig(BaseModel):
    """The project's reports, rendered after every analysis update."""

    model_config = _CONFIG

    templates: list[Literal["spatial"]] = ["spatial"]
    """Which reports to render: ``spatial`` is legacy GHSCI's 12-page spatial
    indicators report. An empty list renders none."""
    languages: dict[str, ReportLanguage] = {"en": ReportLanguage()}
    """The languages to render, keyed by language tag, each with the project's
    own text in that language."""
    publication_ready: bool = False
    """Until results are checked and the summary is written, every page says
    "DRAFT ONLY"."""
    example: bool = False
    """Marks the report as an example (cited as one) rather than a study."""
    doi: str | None = None
    """The report's DOI once registered, e.g. "https://doi.org/10.25439/rmt.c.6012649".
    Default: the report series' DOI."""
    cover_image: ReportImage | None = None
    """The photograph on the cover (21:10, e.g. 2100 x 1000 px)."""
    introduction_image: ReportImage | None = None
    """The photograph at the foot of the introduction page (21:10)."""
    boundary_citation: str = ""
    """The citation of the study-region boundary, for when no boundary layers are
    given (their citations are used instead)."""
    boundary_layers: dict[Literal["administrative", "urban"], BoundaryLayer] = {}
    """The administrative and urban boundaries the study region was cut from,
    drawn with it on the study-region map. Without them the map shows the study
    region alone."""

    @field_validator("languages")
    @classmethod
    def _shipped(cls, value: dict[str, ReportLanguage]) -> dict[str, ReportLanguage]:
        unknown = sorted(set(value) - set(SHIPPED))
        if unknown:
            raise ValueError(
                f"reports are not available in {unknown}; available: {list(SHIPPED)}"
            )
        return value


__all__ = ["BoundaryLayer", "ReportImage", "ReportLanguage", "ReportingConfig"]
