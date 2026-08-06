"""Structured dataset metadata.

Reports cite, attribute, date, and license the data they render. Free-
form blobs aren't enough — reports branch on these fields. See
``docs/architecture/04_CONFIGURATION_MANAGEMENT.md``, "DatasetMetadata".
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

UpdateFrequency = Literal[
    "continuous",
    "daily",
    "weekly",
    "monthly",
    "annual",
    "irregular",
    "static",
]
"""DCAT ``accrualPeriodicity`` vocabulary."""


class DateRange(BaseModel):
    """Closed date range; ``to`` may equal ``from`` for single-day data."""

    # ``from`` is a Python keyword, so the attribute is ``from_``;
    # populate_by_name + alias let JSON/YAML use the natural ``from``
    # spelling that matches DCAT and the architecture doc examples.
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        use_attribute_docstrings=True,
    )

    from_: date = Field(alias="from")
    to: date

    @model_validator(mode="after")
    def _ordered(self) -> DateRange:
        if self.to < self.from_:
            raise ValueError("DateRange.to must be on or after DateRange.from_")
        return self


class DatasetMetadata(BaseModel):
    """Citation, attribution, coverage, and provenance for a dataset.

    Individual fields are optional, but resolution-time validation
    (see ``ghsci.settings.sources.SourceSelection``) requires that, after
    merging preset defaults with user overrides, ``title``,
    ``attribution``, ``license``, and ``citations`` are all populated for
    custom uploads.
    """

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    title: str | None = None
    short_name: str | None = None

    citations: list[str] = []
    attribution: str | None = None
    license: str | None = None
    methodology_url: HttpUrl | None = None

    coverage_temporal: DateRange | None = None
    coverage_spatial: str | None = None

    upstream_version: str | None = None
    retrieved_at: datetime | None = None
    source_url: HttpUrl | None = None
    update_frequency: UpdateFrequency | None = None

    notes: str | None = None


# Canonical provenance for a *generic* OpenStreetMap source (a preset-less OSM
# source authored in the UI, or the resolver's fallback when a source carries no
# metadata). The single source of truth shared by the resolver fallback and the
# test factory, and mirrored by the frontend's OSM_METADATA constant.
# NOTE: the Geofabrik planet *preset* (``catalog/presets.py``) is a distinct
# dataset record with its own SPDX ``ODbL-1.0`` identifier — the same license,
# a different source — so the two intentionally differ.
OSM_DATASET_METADATA = DatasetMetadata(
    title="OpenStreetMap",
    attribution="© OpenStreetMap contributors",
    license="ODbL",
    citations=["OpenStreetMap"],
)

# Provenance for the bundled Las Palmas example OSM extract — the legacy study's
# published 2023-02-21 snapshot. A dedicated record rather than the generic one
# above for the same reason the population and GTFS examples have their own: this
# is one frozen dated file, not "OpenStreetMap in general", and the whole example
# is pinned to that instant (see ``examples.LAS_PALMAS_SNAPSHOT_OVERPASS_DATE``).
OSM_LAS_PALMAS_20230221_DATASET_METADATA = DatasetMetadata(
    title="OpenStreetMap extract, Las Palmas de Gran Canaria (2023-02-21)",
    short_name="OSM 2023-02-21",
    attribution="© OpenStreetMap contributors",
    license="ODbL",
    citations=[
        "OpenStreetMap contributors (2023): Las Palmas de Gran Canaria extract, "
        "https://www.openstreetmap.org (snapshot 2023-02-21)"
    ],
    coverage_spatial="Las Palmas de Gran Canaria, Spain",
    coverage_temporal=DateRange.model_validate(
        {"from": date(2023, 2, 21), "to": date(2023, 2, 21)}
    ),
    # Bundled snapshot, never re-fetched — the live OSM database is continuous,
    # but this file is not it.
    update_frequency="static",
    source_url=HttpUrl("https://www.openstreetmap.org"),
    retrieved_at=datetime(2023, 2, 21, tzinfo=UTC),
)

# Provenance for the bundled Las Palmas example GTFS feed — the exact feed the
# published legacy study used (legacy region config ``gtfs_feeds``: provider
# Guaguas, published 2023, source http://www.guaguas.com/transit/google_transit.zip).
GTFS_GUAGUAS_2023_DATASET_METADATA = DatasetMetadata(
    title="Guaguas GTFS feed (Las Palmas de Gran Canaria, 2023-02-22)",
    short_name="Guaguas GTFS 2023",
    attribution="© Guaguas Municipales, Las Palmas de Gran Canaria",
    license="Public transit feed (see provider terms)",
    citations=[
        "Guaguas Municipales (2023): GTFS feed, "
        "http://www.guaguas.com/transit/google_transit.zip (retrieved 2023-02-22)"
    ],
    # Coverage + cadence, so the Data page's freshness indicator has inputs.
    # ``static`` is the literal truth for a BUNDLED snapshot: the file ships
    # with the package and is never re-fetched, so it is never "due". The live
    # upstream feed does update — that is a different source record.
    coverage_spatial="Las Palmas de Gran Canaria, Spain",
    coverage_temporal=DateRange.model_validate(
        {"from": date(2023, 2, 22), "to": date(2023, 2, 22)}
    ),
    update_frequency="static",
    source_url=HttpUrl("http://www.guaguas.com/transit/google_transit.zip"),
    retrieved_at=datetime(2023, 2, 22, tzinfo=UTC),
)

# Provenance for the bundled Las Palmas example population raster — the GHS-POP
# R2022A E2020 100 m Mollweide tile the published legacy study used. Deliberately
# NOT the ``ghs_pop_2023a`` preset (that record describes the R2023A revision;
# this tile is R2022A and the metadata must tell the truth).
GHS_POP_R2022A_DATASET_METADATA = DatasetMetadata(
    title="GHS-POP E2020 R2022A (100 m, Mollweide, tile R6_C17)",
    short_name="GHS-POP R2022A",
    attribution="© European Union, 1995-2022, Joint Research Centre (JRC)",
    license="CC-BY-4.0",
    citations=[
        "Schiavina M., Freire S., MacManus K. (2022): GHS-POP R2022A - GHS "
        "population grid multitemporal (1975-2030). European Commission, "
        "Joint Research Centre (JRC). doi:10.2905/D6D86A90-4351-4508-99C1-CB074B022C4A"
    ],
    # E2020 = the 2020 epoch of the multitemporal series, i.e. what this tile
    # models. ``static`` for the same reason as the GTFS record above: the tile
    # is bundled, not fetched. The URL is the citation's DOI, resolved.
    coverage_spatial="Las Palmas de Gran Canaria, Spain (GHSL tile R6_C17)",
    coverage_temporal=DateRange.model_validate(
        {"from": date(2020, 1, 1), "to": date(2020, 12, 31)}
    ),
    update_frequency="static",
    source_url=HttpUrl("https://doi.org/10.2905/D6D86A90-4351-4508-99C1-CB074B022C4A"),
)
