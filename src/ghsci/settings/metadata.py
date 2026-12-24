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

    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    title: str | None = None
    short_name: str | None = None

    citations: list[str] = Field(default_factory=list)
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

# Provenance for the Las Palmas 2025 reference run's inputs: each is legacy GHSCI
# 4.16's own file (global-indicators 08f9614e,
# ``process/data/examples/ES_Las_Palmas_2025``, described in its DATA_LICENCES.md),
# copied byte for byte. ``notes`` names the legacy file and its SHA-256, which the
# example's locators pin (``ghsci.bundled_data.BUNDLED_SHA256``); licences are as
# legacy states them. ``static``: bundled, never fetched.
OSM_LAS_PALMAS_20260728_DATASET_METADATA = DatasetMetadata(
    title="OpenStreetMap, Las Palmas de Gran Canaria (OpenStreetMap.fr, 2026-07-28)",
    short_name="OpenStreetMap 2026-07-28",
    attribution="© OpenStreetMap contributors",
    license="ODbL-1.0",
    citations=[
        "OpenStreetMap contributors (2026): Las Palmas extract of 2026-07-28, "
        "OpenStreetMap.fr, "
        "https://download.openstreetmap.fr/extracts/africa/spain/canarias/"
        "las_palmas-latest.osm.pbf"
    ],
    coverage_spatial="Las Palmas de Gran Canaria, Spain (municipality + 2,500 m)",
    coverage_temporal=DateRange.model_validate(
        {"from": date(2026, 7, 28), "to": date(2026, 7, 28)}
    ),
    update_frequency="static",
    source_url=HttpUrl(
        "https://download.openstreetmap.fr/extracts/africa/spain/canarias/"
        "las_palmas-latest.osm.pbf"
    ),
    # The replication timestamp in the PBF header.
    retrieved_at=datetime(2026, 7, 28, 20, 21, tzinfo=UTC),
    notes=(
        "Legacy GHSCI 4.16's own map (global-indicators 08f9614e, "
        "process/data/examples/ES_Las_Palmas_2025/openstreetmap/"
        "las_palmas-260728.osm.pbf), copied byte for byte: the OpenStreetMap.fr "
        "Las Palmas extract of 2026-07-28, clipped by legacy with osmconvert to the "
        "municipality buffered by 2,500 m. SHA-256 "
        "aecd4829d7ce51df92c06795f84ca7563f131fe0716d96ae86994b54cf0923b2. Under the "
        "ODbL 1.0, a database derived from it carries the same share-alike terms."
    ),
)

GHS_POP_E2025_R2023A_DATASET_METADATA = DatasetMetadata(
    title="GHS-POP E2025 R2023A (100 m, Mollweide, tile R6_C17, clipped)",
    short_name="GHS-POP R2023A",
    attribution="© European Union, 1995-2023, Joint Research Centre (JRC)",
    license="CC-BY-4.0",
    citations=[
        "Schiavina M., Freire S., Carioli A., MacManus K. (2023): GHS-POP R2023A - "
        "GHS population grid multitemporal (1975-2030). European Commission, Joint "
        "Research Centre (JRC). doi:10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE"
    ],
    # E2025: the 2025 epoch of the series, which GHSL projects rather than counts.
    coverage_spatial="Las Palmas de Gran Canaria, Spain (municipality + 2,500 m)",
    coverage_temporal=DateRange.model_validate(
        {"from": date(2025, 1, 1), "to": date(2025, 12, 31)}
    ),
    update_frequency="static",
    source_url=HttpUrl("https://doi.org/10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE"),
    # Legacy's ``date_acquired: 20260822``.
    retrieved_at=datetime(2026, 8, 22, tzinfo=UTC),
    notes=(
        "Legacy GHSCI 4.16's own population raster (global-indicators 08f9614e, "
        "process/data/examples/ES_Las_Palmas_2025/population/ghsl_100m/"
        "GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R6_C17.tif), copied byte for "
        "byte: tile R6_C17 clipped by legacy to the municipality buffered by "
        "2,500 m, in the tile's own Mollweide grid (no resampling), 485,053 people. "
        "SHA-256 228f6e3b48355a324e4422f2046c7d9308094684d7186d41f5906c36e0fe2764."
    ),
)

GTFS_GUAGUAS_2025_DATASET_METADATA = DatasetMetadata(
    title="Guaguas GTFS feed (Las Palmas de Gran Canaria, 2025)",
    short_name="Guaguas GTFS 2025",
    attribution="© Guaguas Municipales, Las Palmas de Gran Canaria",
    # Legacy's DATA_LICENCES.md: "published by the operator for public reuse in the
    # GTFS format; no separate licence statement is distributed with the feed.
    # Credit Guaguas." Not a licence, so none is named.
    license="Not stated: the feed carries no licence (see notes)",
    citations=[
        "Guaguas Municipales (2025): GTFS feed, "
        "https://www.guaguas.com/transit/google_transit.zip"
    ],
    coverage_spatial="Las Palmas de Gran Canaria, Spain",
    # The analysis window legacy chose: no service exception falls inside it.
    coverage_temporal=DateRange.model_validate(
        {"from": date(2025, 4, 5), "to": date(2025, 6, 4)}
    ),
    update_frequency="static",
    source_url=HttpUrl("https://www.guaguas.com/transit/google_transit.zip"),
    # The day legacy downloaded and repacked it: every member of the zip is dated
    # 2026-08-22 (legacy's config records no retrieval date for the feed).
    retrieved_at=datetime(2026, 8, 22, tzinfo=UTC),
    notes=(
        "Legacy GHSCI 4.16's own feed (global-indicators 08f9614e, "
        "process/data/examples/ES_Las_Palmas_2025/gtfs/"
        "gtfs_es_las_palmas_guaguas.zip), copied byte for byte: the operator's "
        "published feed repacked by legacy without its __MACOSX entries, 47 bus "
        "routes of one agency. SHA-256 "
        "48915294d6adced371aebc6928d660ab60a31ae8525f4fabd51986dc4afcfb44. Licence: "
        "the feed ships with no licence statement; legacy describes it as published "
        "by the operator for public reuse in the GTFS format and asks for credit to "
        "Guaguas."
    ),
)
