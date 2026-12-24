"""Report rendering and basemap deployment settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ghsci.settings.deployment._shared import _empty_str_to_none


class BasemapSource(BaseModel):
    """Imagery the report's maps are drawn on. It is fetched once per data
    generation and frozen into the report's files (``ghsci.reports.basemap``),
    so rendering never touches the network."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    """An XYZ tile template (``{z}``, ``{x}``, ``{y}``; Web Mercator tiles),
    any raster GDAL reads (a cloud-optimised GeoTIFF URL as ``/vsicurl/...``, a
    file), or, with ``stac_collection``, a STAC API."""
    stac_collection: str | None = None
    """A STAC collection of scenes with a true-colour ``visual`` asset (such as
    Sentinel-2's): the maps draw one clear day of it (``ghsci.reports.basemap``)."""
    attribution: str
    """The credit printed on the maps. For a STAC source, ``{year}`` and
    ``{date}`` become the year and date the scenes were taken."""
    licence: str
    """The imagery's licence (an SPDX identifier, or ``other``), recorded with
    the frozen file."""
    licence_url: str | None = None
    """Where the licence is written, linked from the frozen file."""
    max_zoom: int = Field(default=17, ge=0, le=24)
    """The deepest tile level requested (the finest resolution worth fetching)."""


#: Copernicus Sentinel-2 (level 2A, 10 m) from Earth Search, Element 84's
#: STAC API over the AWS open-data copy: one clear day of the last year, no
#: account. Copernicus data is free and open, commercial use included, with
#: this credit.
COPERNICUS_SENTINEL2 = BasemapSource(
    url="https://earth-search.aws.element84.com/v1",
    stac_collection="sentinel-2-c1-l2a",
    attribution="Contains modified Copernicus Sentinel data {year} (Sentinel-2, {date})",
    licence="other",
    licence_url="https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice",
    max_zoom=14,  # about 10 m, Sentinel-2's own resolution
)


class ReportingSettings(BaseModel):
    """Operator knobs for the PDF reports."""

    model_config = ConfigDict(extra="forbid")

    basemap: BasemapSource | None = COPERNICUS_SENTINEL2
    """The maps' imagery; null draws the maps on white. Override with
    ``GHSCI_REPORTING__BASEMAP='{"url": ..., "attribution": ..., "licence": ...}'``
    or ``GHSCI_REPORTING__BASEMAP=null``."""
    basemap_timeout_s: int = Field(default=30, ge=1)
    """Seconds to wait for each imagery request before the report goes ahead
    without a basemap; a connection not made within 5 s gives up sooner, and
    when the first map's fetch fails the report's other maps don't try."""
    fonts_dir: Path | None = None
    """A directory of fonts the reports use beside the shipped ones: the
    Chinese and Japanese ones (Noto Sans SC / TC / JP), which
    ``deploy/install-report-fonts.sh`` installs and ``deploy/release.sh`` points
    this at. Without them a report in ja, zh or zh-Hant is refused, never
    printed with missing glyphs."""

    @field_validator("fonts_dir", mode="before")
    @classmethod
    def _empty_fonts_is_unset(cls, value: Any) -> Any:
        return _empty_str_to_none(value)
