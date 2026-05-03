"""Loader registry stub.

Real ``@source_loader`` registration ships in M5. Until then the
registry exists as a typed empty surface so the catalog API and
``SourceSelection`` resolution have something to look up against
without special-casing the empty case.
"""

from __future__ import annotations

import os
from typing import Literal

from pydantic import BaseModel, ConfigDict


class LoaderEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    provider: str
    integration_role: Literal[
        "population", "osm", "gtfs", "urban_region", "reference_benchmark", "custom"
    ]
    storage_type: Literal["raster", "vector", "tabular", "network", "gtfs"]
    description: str | None = None


class LoaderRegistry:
    """Read-only registry; populated by ``@source_loader`` decorators in M5."""

    def __init__(self) -> None:
        self._entries: dict[str, LoaderEntry] = {}

    def register(self, entry: LoaderEntry) -> None:
        self._entries[entry.slug] = entry

    def get(self, slug: str) -> LoaderEntry | None:
        return self._entries.get(slug)

    def list(self) -> list[LoaderEntry]:
        return sorted(self._entries.values(), key=lambda e: e.slug)

    def __contains__(self, slug: object) -> bool:
        return isinstance(slug, str) and slug in self._entries


loader_registry = LoaderRegistry()
"""Process-global instance. M5+ populates it via ``@source_loader``."""


_PLACEHOLDER_ENV_VAR = "GHSCI_M1_PLACEHOLDER_LOADERS"
_PLACEHOLDER_LOADERS: tuple[LoaderEntry, ...] = (
    LoaderEntry(
        slug="ghs_pop_loader",
        provider="GHS-POP",
        integration_role="population",
        storage_type="raster",
        description="Global Human Settlement population raster (M5 implementation).",
    ),
    LoaderEntry(
        slug="osm_loader",
        provider="OpenStreetMap",
        integration_role="osm",
        storage_type="vector",
        description="OSM PBF extract (M7 implementation).",
    ),
    LoaderEntry(
        slug="ghs_ucdb_loader",
        provider="GHS-UCDB",
        integration_role="urban_region",
        storage_type="vector",
    ),
    LoaderEntry(
        slug="gtfs_loader",
        provider="GTFS",
        integration_role="gtfs",
        storage_type="gtfs",
        description="General Transit Feed Spec (M9 implementation).",
    ),
    LoaderEntry(
        slug="custom_geotiff_loader",
        provider="user",
        integration_role="custom",
        storage_type="raster",
        description="Generic single-band GeoTIFF loader.",
    ),
)


def _placeholders_enabled() -> bool:
    """Default ``true`` until M5 replaces with real ``@source_loader`` entries."""

    return os.environ.get(_PLACEHOLDER_ENV_VAR, "true").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


if _placeholders_enabled():
    for _entry in _PLACEHOLDER_LOADERS:
        loader_registry.register(_entry)
