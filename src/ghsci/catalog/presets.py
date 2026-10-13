"""Dataset preset registry — Layer A2 catalog of selectable presets.

A ``DatasetPreset`` bundles default loader params with citation /
attribution / license / coverage metadata for a published dataset.
Users select a preset on a ``SourceSelection`` and inherit everything
they don't explicitly override.

In-process only: the once-planned per-project DB table was dropped unused —
the registry lives in code, which is where the source of truth belongs
anyway (bundled presets ship with the app, not with each project).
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
        loader="raster_grid_loader",
        # GHS-POP is supplied as an uploaded/operator raster (``source_path``); grid
        # and attribute params are resolver-owned. The preset's value is the
        # provenance metadata below, plus the one thing only the *product* can tell
        # us: what its NoData means. ``resolution_m`` / ``year`` were leftovers from
        # the removed GhsPopLoader and are not ``RasterGridLoaderParams`` fields
        # (which is ``extra="forbid"``).
        #
        # nodata_policy="zero": GHS-POP is a modelled *count* surface whose NoData
        # marks area outside the modelled land grid (ocean), i.e. no residents — not
        # unknown residents. Cited: JRC GHSL Data Package 2023, GHS-POP R2023A.
        default_params={
            "dataset_id": "ghs_pop_2023a",
            "value_semantics": "count",
            "nodata_policy": "zero",
        },
        metadata=DatasetMetadata(
            title="Global Human Settlement Population (GHS-POP) 2023A",
            short_name="GHS-POP",
            citations=[
                "Schiavina M., Freire S., MacManus K. (2023): GHS-POP R2023A "
                "- GHS population grid multitemporal (1975-2030). European "
                "Commission, Joint Research Centre (JRC). "
                "doi:10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE",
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
        id="worldpop_r2025a",
        loader="raster_grid_loader",
        # Auto-fetch the population raster for the project AOI (Mode B). The
        # ``fetch`` default is COMPLETE (provider + variant) because preset/user
        # params shallow-merge. The resolver injects ``year`` (from target_year);
        # the loader downloads the per-country raster + windows the AOI at run
        # time. Constrained R2025A (2015-2030, 100 m); unconstrained falls back
        # to the 2000-2020 product (R2025A has no unconstrained 100 m).
        #
        # nodata_policy="zero": WorldPop's per-country population-count rasters carry
        # NoData wherever they place nobody: the sea, the ground beyond the national
        # boundary, and (in the constrained product) every unsettled pixel on land:
        # Spain's file holds a value in 2.8% of its pixels. Unpopulated by
        # construction rather than unmeasured.
        # Cited as the constrained R2025A release (DOI 10.5258/SOTON/WP00839); an
        # unconstrained run is certified and cited as the 2000-2020 release instead.
        default_params={
            "dataset_id": "worldpop_r2025a",
            "value_semantics": "count",
            "fetch": {"provider": "worldpop", "variant": "constrained"},
            "nodata_policy": "zero",
        },
        metadata=DatasetMetadata(
            title="WorldPop Global Population (R2025A, 100 m)",
            short_name="WorldPop",
            citations=[
                "Bondarenko M., Priyatikanto R., Tejedor Garavito N., Zhang "
                "W., McKeen T., Cunningham A., Woods T., Hilton J., Cihan D., "
                "Nosatiuk B., Brinkhoff T., Tatem A., Sorichetta A. (2025): "
                "Constrained estimates of 2015-2030 total number of people "
                "per grid square at a resolution of 3 arc (approximately 100m "
                "at the equator) R2025A version v1. University of "
                "Southampton. doi:10.5258/SOTON/WP00839",
            ],
            attribution="© WorldPop, University of Southampton",
            license="CC-BY-4.0",
            coverage_temporal=DateRange.model_validate(
                {"from": date(2000, 1, 1), "to": date(2030, 12, 31)}
            ),
            coverage_spatial="Global (per-country)",
            upstream_version="WorldPop-R2025A",
            update_frequency="irregular",
        ),
    ),
    DatasetPreset(
        id="ghsl_ghs_pop_r2023a",
        loader="raster_grid_loader",
        # Auto-fetch the GHSL GHS-POP 100 m World Mollweide tiles for the AOI
        # (Mode B): the product's native grid, which the canonical grid shares, so
        # canonical allocation is an exact block sum. The resolver injects the
        # project's ``year`` as requested; the fetch resolves it to the nearest
        # GHSL epoch (``resolve_fetch_product``), downloads the covering tile(s),
        # mosaics + clips, and provenance records the epoch actually used.
        #
        # nodata_policy="zero": same product as ``ghs_pop_2023a`` — NoData is
        # unmodelled (ocean) area, not unknown population. Cited: JRC GHSL Data
        # Package 2023, GHS-POP R2023A.
        default_params={
            "dataset_id": "ghsl_ghs_pop_r2023a",
            "value_semantics": "count",
            "fetch": {"provider": "ghsl"},
            "nodata_policy": "zero",
        },
        metadata=DatasetMetadata(
            title="GHSL GHS-POP R2023A (100 m)",
            short_name="GHS-POP",
            citations=[
                "Schiavina M., Freire S., MacManus K. (2023): GHS-POP R2023A "
                "- GHS population grid multitemporal (1975-2030). European "
                "Commission, Joint Research Centre (JRC). "
                "doi:10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE",
            ],
            attribution="© European Commission JRC",
            license="CC-BY-4.0",
            coverage_temporal=DateRange.model_validate(
                {"from": date(1975, 1, 1), "to": date(2030, 12, 31)}
            ),
            coverage_spatial="Global",
            upstream_version="GHS-POP-R2023A-54009-100",
            update_frequency="irregular",
        ),
    ),
    DatasetPreset(
        id="osm_geofabrik_planet_latest",
        loader="osm_loader",
        # Mode-B auto-fetch pinned to Geofabrik (QuackOSM discovers the
        # smallest extract containing the project AOI; "planet" = global
        # coverage, not a literal planet download). ``osm_extract_source``
        # is the real ``OsmLoaderParams`` field — the loader model is
        # ``extra="forbid"``, so invented keys would fail every apply that
        # selects this preset (see test_preset_default_params_match_loader).
        default_params={"osm_extract_source": "Geofabrik"},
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
):
    preset_registry.register(_preset)
