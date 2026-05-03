"""Dataset preset registry — Layer A2 catalog of selectable presets.

A ``DatasetPreset`` bundles default loader params with citation /
attribution / license / coverage metadata for a published dataset.
Users select a preset on a ``SourceSelection`` and inherit everything
they don't explicitly override.

Backed by ``catalog.dataset_preset`` in the per-project DB once that
table lands (M3 migration); for M1 the registry lives in code, which is
where the source of truth belongs anyway — bundled presets ship with
the app, not with each project.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.settings.metadata import DatasetMetadata, DateRange


class DatasetPreset(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    loader: str
    default_params: dict[str, Any] = {}
    metadata: DatasetMetadata


class UnknownPresetError(LookupError):
    code = "unknown_preset"


class PresetRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, DatasetPreset] = {}

    def register(self, preset: DatasetPreset) -> None:
        if preset.id in self._entries:
            raise ValueError(f"duplicate dataset_preset id: {preset.id}")
        self._entries[preset.id] = preset

    def get(self, preset_id: str) -> DatasetPreset:
        try:
            return self._entries[preset_id]
        except KeyError as exc:
            raise UnknownPresetError(preset_id) from exc

    def list(self, *, loader: str | None = None) -> list[DatasetPreset]:
        items: list[DatasetPreset] = list(self._entries.values())
        if loader is not None:
            items = [p for p in items if p.loader == loader]
        return sorted(items, key=lambda p: p.id)

    def __contains__(self, preset_id: object) -> bool:
        return isinstance(preset_id, str) and preset_id in self._entries


preset_registry = PresetRegistry()
"""Process-global preset registry, seeded with the v1 bundled presets."""


for _preset in (
    DatasetPreset(
        id="ghs_pop_2023a",
        loader="ghs_pop_loader",
        default_params={"resolution_m": 100, "year": 2020},
        metadata=DatasetMetadata(
            title="Global Human Settlement Population (GHS-POP) 2023A",
            short_name="GHS-POP",
            citations=[
                "Schiavina M., Freire S., MacManus K. (2023). "
                "GHS-POP R2023A — GHS population grid multitemporal. "
                "European Commission, Joint Research Centre (JRC).",
            ],
            attribution="© European Commission JRC",
            license="CC-BY-4.0",
            coverage_temporal=DateRange.model_validate(
                {"from": date(1975, 1, 1), "to": date(2030, 12, 31)}
            ),
            coverage_spatial="Global",
            upstream_version="GHS-POP-R2023A",
            update_frequency="irregular",
        ),
    ),
    DatasetPreset(
        id="osm_geofabrik_planet_latest",
        loader="osm_loader",
        default_params={"source": "geofabrik", "extract": "planet"},
        metadata=DatasetMetadata(
            title="OpenStreetMap planet extract (Geofabrik)",
            short_name="OSM Planet",
            citations=["© OpenStreetMap contributors. https://www.openstreetmap.org"],
            attribution="© OpenStreetMap contributors",
            license="ODbL-1.0",
            coverage_spatial="Global",
            update_frequency="weekly",
        ),
    ),
    DatasetPreset(
        id="ghs_ucdb_2023a",
        loader="ghs_ucdb_loader",
        default_params={"vintage": "2023A"},
        metadata=DatasetMetadata(
            title="Global Human Settlement Urban Centre Database (GHS-UCDB)",
            short_name="GHS-UCDB",
            citations=[
                "Florczyk A. et al. (2019). GHS Urban Centre Database 2015. "
                "European Commission, Joint Research Centre.",
            ],
            attribution="© European Commission JRC",
            license="CC-BY-4.0",
            coverage_spatial="Global",
            update_frequency="irregular",
        ),
    ),
):
    preset_registry.register(_preset)
