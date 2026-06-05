"""Structured dataset metadata.

Reports cite, attribute, date, and license the data they render. Free-
form blobs aren't enough — reports branch on these fields. See
``docs/architecture/04_CONFIGURATION_MANAGEMENT.md``, "DatasetMetadata".
"""

from __future__ import annotations

from datetime import date, datetime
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
