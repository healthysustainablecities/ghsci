"""Project-DB provisioning for an apply — the side-effecting half of the
resolver.

``provision_apply`` performs every idempotent project-DB write the apply needs
(feature-type upserts, source-catalog registrations, the Layer-A walkability
benchmark bootstrap) and returns the resulting ids as a ``Provisioned`` value.
The param-shaping half (``apply_resolution``) then consumes those ids without
touching the backend, so resolution is a pure function and unit-testable.

OSM is a mandatory source (``ProjectSources.osm`` is required), so the OSM
feature types + sources are always provisioned, as are the greenness and urban
heat sources; only the GTFS and custom-area sources are conditional (on
``sources.gtfs``, ``custom_areas``). Without GTFS or custom areas, provisioning
retires what an earlier run wrote for it, since no loader in the plan will.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, HttpUrl

from ghsci.catalog.resolution import resolve_source_selection
from ghsci.loaders.pins import URBAN_HEAT_DATASETS
from ghsci.settings.green_space import EARTH_ENGINE_METHODS
from ghsci.settings.metadata import DatasetMetadata
from ghsci.settings.project_config import ProjectConfig
from ghsci.storage.ids import DataSourceId, FeatureTypeId
from ghsci.storage.interfaces.backend import ProjectBackend

# Fallback for a source whose resolved metadata is missing entirely (an OSM or
# GTFS entry with no preset provenance). Says so rather than inventing one.
_UNKNOWN_CITATION = {
    "title": "Unspecified source",
    "attribution": "No attribution recorded",
    "license": "Unknown",
    "citations": [],
}


@dataclass(frozen=True)
class Dataset:
    """A dataset a step reads: its name, credit and licence (for a layer loader,
    what its source row says), and who publishes it where, for the Data page."""

    title: str
    attribution: str
    licence: str
    provider: str
    url: str


_SENTINEL2 = Dataset(
    title="Sentinel-2 L2A",
    attribution="Contains modified Copernicus Sentinel data",
    licence="Copernicus Sentinel data terms",
    provider="ESA Copernicus, through Earth Search (Element 84)",
    url="https://earth-search.aws.element84.com/v1/collections/sentinel-2-c1-l2a",
)
#: The year's NDVI when Earth Engine built it (ADR 0023): its sentinel's ``method``
#: says which copy of the scenes was read.
EARTH_ENGINE_SENTINEL2 = Dataset(
    title="Sentinel-2 L2A (harmonized)",
    attribution=_SENTINEL2.attribution,
    licence=_SENTINEL2.licence,
    provider="ESA Copernicus, through Google Earth Engine",
    url="https://developers.google.com/earth-engine/datasets/catalog/"
    "COPERNICUS_S2_SR_HARMONIZED",
)
_LANDSAT = Dataset(
    title="Landsat 8 Collection 2 (Level-2 and top of atmosphere)",
    attribution="Landsat 8 courtesy of the U.S. Geological Survey",
    licence="Public domain (USGS)",
    provider="U.S. Geological Survey, through Microsoft Planetary Computer and USGS M2M",
    url="https://planetarycomputer.microsoft.com/dataset/landsat-c2-l2",
)
#: The hot season's Landsat under ``legacy_ee``: legacy's two Tier 1 collections.
EARTH_ENGINE_LANDSAT = Dataset(
    title="Landsat 8 Collection 2 Tier 1 (Level-2 and top of atmosphere)",
    attribution=_LANDSAT.attribution,
    licence=_LANDSAT.licence,
    provider="U.S. Geological Survey, through Google Earth Engine",
    url="https://developers.google.com/earth-engine/datasets/catalog/"
    "LANDSAT_LC08_C02_T1_L2",
)
#: The raster layers, each a loader of its own: its feature type's name, then the
#: dataset it reads.
_LAYERS = {
    "ndvi_year": ("NDVI, year", _SENTINEL2),
    "landsat_hot_season": ("Surface temperature, hot season", _LANDSAT),
    "s2_hot_season": ("Vegetation and built-up, hot season", _SENTINEL2),
}
#: What urban heat reads besides the composites' scenes, for the Data page and the
#: ``urban_heat`` credit, by key. Titles are the pins' names (``loaders.pins``), so the
#: page and a pin's error say the same; credit, licence and DOI are the ones each
#: dataset's publisher states.
_WORLDPOP_TERMS = "CC BY 4.0"
_GUHVI = "projects/ee-global-indicators/assets/GUHVI"
HEAT_DATASETS: dict[str, Dataset] = {
    "modis": Dataset(
        title="MODIS Terra land surface temperature (MOD11A1 v6.1)",
        attribution="MOD11A1 v6.1 (Wan, Hook and Hulley; NASA LP DAAC)",
        licence="No restrictions (NASA Earth science data policy)",
        provider="NASA LP DAAC, through Microsoft Planetary Computer",
        url="https://planetarycomputer.microsoft.com/dataset/modis-11A1-061",
    ),
    "modis_ee": Dataset(
        title="MODIS Terra land surface temperature (MOD11A1 v6.1)",
        attribution="MOD11A1 v6.1 (Wan, Hook and Hulley; NASA LP DAAC)",
        licence="No restrictions (NASA Earth science data policy)",
        provider="NASA LP DAAC, through Google Earth Engine",
        url="https://developers.google.com/earth-engine/datasets/catalog/MODIS_061_MOD11A1",
    ),
    "lcz": Dataset(
        title=URBAN_HEAT_DATASETS["lcz"],
        attribution="Global LCZ map v3 (Demuzere et al., 2022)",
        licence="CC BY 4.0",
        provider="Demuzere et al., through Zenodo",
        url="https://doi.org/10.5281/zenodo.8419340",
    ),
    "lcz_ee": Dataset(
        title=URBAN_HEAT_DATASETS["lcz"],
        attribution="Global LCZ map (Demuzere et al., 2022)",
        licence="CC BY 4.0",
        provider="Demuzere et al., through Google Earth Engine",
        url="https://developers.google.com/earth-engine/datasets/catalog/"
        "RUB_RUBCLIM_LCZ_global_lcz_map_latest",
    ),
    "worldpop_age": Dataset(
        title=URBAN_HEAT_DATASETS["age_structure"],
        attribution="WorldPop R2025A age structure (WorldPop, University of Southampton)",
        licence=_WORLDPOP_TERMS,
        provider="WorldPop, University of Southampton",
        url="https://doi.org/10.5258/SOTON/WP00842",
    ),
    "worldpop_ee": Dataset(
        title=URBAN_HEAT_DATASETS["age_structure"],
        attribution="WorldPop Global Project age and sex structures, 100 m, "
        "constrained, unadjusted (WorldPop, University of Southampton)",
        licence=_WORLDPOP_TERMS,
        provider="WorldPop, through Google Earth Engine",
        url="https://developers.google.com/earth-engine/datasets/catalog/"
        "WorldPop_GP_100m_pop_age_sex_cons_unadj",
    ),
    "grdi": Dataset(
        title=URBAN_HEAT_DATASETS["grdi"],
        attribution=(
            "GRDI v1 (CIESIN, Columbia University; NASA SEDAC), whose SHDI layer "
            "derives from Global Data Lab's SHDI v4.0"
        ),
        licence="CC BY 4.0; Global Data Lab terms (non-commercial use)",
        provider="NASA SEDAC",
        url="https://doi.org/10.7927/3xxe-ap97",
    ),
    "water": Dataset(
        title=URBAN_HEAT_DATASETS["water"],
        attribution="© OpenStreetMap contributors",
        licence="ODbL 1.0",
        provider="OpenStreetMap, through osmdata.openstreetmap.de",
        url="https://osmdata.openstreetmap.de/data/water-polygons.html",
    ),
    # legacy's own copies, a third party's: their terms are not stated
    "guhvi": Dataset(
        title=URBAN_HEAT_DATASETS["heat_assets"],
        attribution="GUHVI assets of the ee-global-indicators Earth Engine project "
        "(SHDI after Global Data Lab; coastlines © OpenStreetMap contributors)",
        licence="Not stated by the asset owner; Global Data Lab terms; ODbL 1.0",
        provider="ee-global-indicators, through Google Earth Engine",
        url=f"https://code.earthengine.google.com/?asset={_GUHVI}",
    ),
}
#: What each heat method reads besides the composites' scenes, by ``HEAT_DATASETS``
#: key: the season's MODIS first.
HEAT_METHOD_DATASETS: dict[str, tuple[str, ...]] = {
    "legacy_open": ("modis", "lcz", "worldpop_age", "grdi", "water"),
    "legacy_ee": ("modis_ee", "lcz_ee", "worldpop_ee", "guhvi"),
}
#: The dataset each layer reads, by the layer's role.
LAYER_DATASETS: dict[str, Dataset] = {
    slug: dataset for slug, (_, dataset) in _LAYERS.items()
}
#: Earth Engine's copy of each layer's scenes.
_EARTH_ENGINE_LAYERS: dict[str, Dataset] = {
    "ndvi_year": EARTH_ENGINE_SENTINEL2,
    "landsat_hot_season": EARTH_ENGINE_LANDSAT,
    "s2_hot_season": EARTH_ENGINE_SENTINEL2,
}


def layer_dataset(slug: str, method: object) -> Dataset:
    """The dataset layer ``slug`` read under ``method`` (green's for the year's NDVI,
    heat's for the hot-season layers): Earth Engine's copy under an Earth Engine
    method."""
    on_ee = (
        method in EARTH_ENGINE_METHODS if slug == "ndvi_year" else method == "legacy_ee"
    )
    return _EARTH_ENGINE_LAYERS[slug] if on_ee else LAYER_DATASETS[slug]


def _dataset_citation(d: Dataset) -> dict[str, Any]:
    """A source row's citation, as ``d`` credits its data."""
    return {
        "title": d.title,
        "attribution": d.attribution,
        "license": d.licence,
        "citations": [],
    }


def heat_citation(method: str) -> dict[str, Any]:
    """The ``urban_heat`` credit under ``method``: the composites' scenes and every
    other dataset the method reads."""
    datasets = [
        layer_dataset(slug, method) for slug in ("landsat_hot_season", "s2_hot_season")
    ] + [HEAT_DATASETS[key] for key in HEAT_METHOD_DATASETS[method]]
    return {
        "title": "Global urban heat vulnerability index inputs",
        "attribution": ". ".join(
            f"{d.attribution}, through {d.provider.split(', through ')[-1]}"
            if ", through " in d.provider
            else d.attribution
            for d in datasets
        ),
        "license": "; ".join(dict.fromkeys(d.licence for d in datasets)),
        "citations": [],
    }


def _derived_citation(
    title: str,
    attribution: str = "Derived from the project's own inputs",
) -> dict[str, Any]:
    """Citation for a chain link with no external upstream attribution.

    ``region``, ``network``, ``sample_points``, ``poi`` and ``open_space`` are
    all produced from the project's own inputs, so there is nothing upstream to
    attribute — but each still needs a truthful ``title``, because the Data
    page uses it as the source card's heading. ``citations`` is empty (there is
    nothing to cite), which keeps the "Cite this source" block off those cards.

    ``license`` is "Unknown", not a concrete SPDX id: an uploaded AOI carries
    whatever terms the user's own file carries, and the OSM-derived links
    inherit OSM's. Neither is knowable here, so claiming one would be a
    fabrication on a page whose whole job is provenance.
    """
    return {
        "title": title,
        "attribution": attribution,
        "license": "Unknown",
        "citations": [],
    }


def _citation(
    meta: DatasetMetadata | None,
    *,
    fallback: dict[str, Any] = _UNKNOWN_CITATION,
) -> dict[str, Any]:
    """Source-catalog ``citation`` dict from dataset metadata.

    The single assembly point for the ``{"title", "attribution",
    "license", "citations"}`` shape ``register_or_get_source`` expects —
    OSM, GTFS, and population all route through here so the keys can
    never drift between call sites. ``meta`` should be the RESOLVED
    metadata (``resolve_source_selection(...).metadata``) so preset-backed
    sources carry the preset's provenance, not a hardcoded fallback.
    """
    if meta is None:
        return dict(fallback)
    return {
        "title": meta.title,
        "attribution": meta.attribution,
        "license": meta.license,
        "citations": list(meta.citations),
        "short_name": meta.short_name,
        "methodology_url": _url(meta.methodology_url),
    }


def _url(value: HttpUrl | None) -> str | None:
    """``HttpUrl`` -> ``str`` for the DuckDB parameter binding."""
    return None if value is None else str(value)


def _coverage(meta: DatasetMetadata | None) -> dict[str, Any]:
    """Source-catalog ``coverage`` dict from dataset metadata.

    Keys match what ``register_or_get_source`` reads (``temporal_from``,
    ``temporal_to``, ``spatial``); ``DatasetMetadata`` groups the two dates
    into one ``DateRange``, so this is where that shape is flattened.
    """
    if meta is None:
        return {}
    span = meta.coverage_temporal
    return {
        "temporal_from": span.from_ if span is not None else None,
        "temporal_to": span.to if span is not None else None,
        "spatial": meta.coverage_spatial,
    }


def _provenance(meta: DatasetMetadata | None) -> dict[str, Any]:
    """Source-catalog ``provenance`` dict from dataset metadata.

    ``expected_update_frequency`` is renamed from ``update_frequency`` across
    this boundary (the DCAT ``accrualPeriodicity`` value the Data page's
    freshness indicator reads, per ``05_DATA_PIPELINE.md`` "Source
    registration checklist"). ``last_known_upstream_version`` stays unset —
    nothing performs the conditional upstream re-check that would fill it yet.
    """
    if meta is None:
        return {}
    return {
        "source_url": _url(meta.source_url),
        "expected_update_frequency": meta.update_frequency,
        "retrieved_at": meta.retrieved_at,
    }


class Provisioned(BaseModel):
    """The project-DB ids ``provision_apply`` created, consumed by resolution.

    ``feature_type_ids`` is keyed by ``type_slug`` (region, grid_cell, network,
    sample_point, poi, open_space, pt_stop); ``sources`` is keyed by the
    loader **integration role** (matching ``params_by_role`` keys) — note the
    population raster source lives under ``"raster_grid"`` (its role), even
    though the catalog slot is ``"population"``.
    """

    model_config = ConfigDict(extra="forbid")

    feature_type_ids: dict[str, FeatureTypeId]
    sources: dict[str, DataSourceId]


#: The reviewed method's own-pixel keys: no method writes them now, so a method change
#: retires them with the rest.
RETIRED_HEAT_KEYS = ("lst_c_cell", "albedo_cell", "ndvi_hot_cell", "ndbi_cell")
#: The heat loaders' features: the season and the two hot-season layers.
HEAT_FEATURE_TYPES = ("heat_season", "landsat_hot_season", "s2_hot_season")


def _retire_heat_of_other_method(backend: ProjectBackend, method: str) -> bool:
    """Retire every current heat value and layer when one was made by another method
    (spec §6.2): whether the new method's run succeeds or not, no value of the old
    one stays current beside it. The method is read from the current season's
    sentinel and from the run that wrote the first current heat observation; a
    missing one (values from before the legacy methods) counts as another. Returns
    whether anything was retired."""
    from ghsci.loaders.builtins.urban_heat import OBSERVATION_KEYS

    keys = tuple(dict.fromkeys((*OBSERVATION_KEYS, *RETIRED_HEAT_KEYS)))
    layers = {
        slug: backend.feature.list_current_features(feature_type_slug=slug, limit=1)
        for slug in HEAT_FEATURE_TYPES
    }
    found = [
        (f.attributes_json or {}).get("method") for f in layers["heat_season"]
    ] or ([None] if any(layers.values()) else [])
    for key in keys:
        rows = backend.observation.list_current_observations(
            attribute_key=key, feature_type_slug="grid_cell", limit=1
        )
        if rows:
            run = backend.ingestion_run.get(rows[0].ingestion_run_id)
            found.append((run.details_json or {}).get("method"))
            break
    if all(m == method for m in found):
        return False
    for key in keys:
        backend.observation.retire_current_observations_of_key(key)
    for slug in HEAT_FEATURE_TYPES:
        backend.feature.retire_current_features_of_type(slug)
    return True


def provision_apply(
    project_config: ProjectConfig,
    project_backend: ProjectBackend,
) -> Provisioned:
    """Idempotently provision the apply's feature types + sources.

    Relies on each repository's ``register_or_get`` / ``upsert`` semantics —
    safe to re-run. Returns the created ids for ``apply_resolution`` to shape
    into ``params_by_role`` without any further backend access.
    """
    backend = project_backend
    ft: dict[str, FeatureTypeId] = {}
    src: dict[str, DataSourceId] = {}

    # ---- Base feature types: region + grid_cell -------------------
    ft["region"] = backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    ).id
    ft["grid_cell"] = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
        # Required so the worker can perform direct containment grouping for
        # Family-5 (city roll-ups: pop_*) indicators — without it,
        # ``IndicatorResultInput(grouped_by='region')`` on a grid_cell-grain
        # upstream raises "transitive grouping is not supported".
        parent_type_slug="region",
    ).id

    # ---- Base sources: region + population (raster_grid role) ------
    src["region"] = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        # The data-source catalog CATEGORY for the project's region (AOI).
        integration_role="region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        # The AOI is the project's own input (uploaded file, place query, WKT,
        # GeoJSON or bbox — every RegionDefinition kind), not something derived
        # downstream, hence its own attribution.
        citation=_derived_citation(
            "Study region boundary",
            "Defined in the project configuration",
        ),
    ).id

    # Single raster source — RasterGridLoader emits both grid_cell features
    # (geometry = pixel polygon) and per-pixel observations. No separate grid
    # source needed: the raster IS the grid. Stored under the "raster_grid"
    # role key (matching params_by_role) though the catalog slot is "population".
    # This catalog row is the stable logical population slot. Product-specific
    # provider/citation/vintage live immutably on each ingestion-run allocation
    # manifest; otherwise switching GHS-POP ↔ WorldPop freezes the first product's
    # citation onto later observations.
    # Coverage + cadence ARE slot-level (which years, which extent, how often the
    # product republishes), so they come from the resolved metadata even though
    # the citation above deliberately does not.
    resolved_population = resolve_source_selection(project_config.sources.population)
    src["raster_grid"] = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="population-slot",
        storage_type="raster",
        integration_role="population",
        loader=project_config.sources.population.loader,
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Project population raster slot",
            "attribution": "See ingestion-run allocation manifest",
            "license": "See ingestion-run allocation manifest",
            "citations": ["Product provenance is versioned per ingestion run"],
        },
        coverage=_coverage(resolved_population.metadata),
        provenance=_provenance(resolved_population.metadata),
    ).id

    # ---- OSM-chain feature types ----------------------------------
    ft["network"] = backend.feature_type.upsert_feature_type(
        type_slug="network",
        name="Pedestrian Network",
        geometry_family="polygon",
    ).id
    ft["sample_point"] = backend.feature_type.upsert_feature_type(
        type_slug="sample_point",
        name="Sample Point",
        geometry_family="point",
        # Required so the worker can perform direct containment grouping for
        # Family-2-gc / Family-4 (grid roll-ups) indicators.
        parent_type_slug="grid_cell",
    ).id
    ft["poi"] = backend.feature_type.upsert_feature_type(
        type_slug="poi",
        name="Point of Interest",
        geometry_family="point",
    ).id
    ft["open_space"] = backend.feature_type.upsert_feature_type(
        type_slug="open_space",
        name="Public Open Space",
        geometry_family="polygon",
    ).id
    ft["pt_stop"] = backend.feature_type.upsert_feature_type(
        type_slug="pt_stop",
        name="Public Transit Stop",
        geometry_family="point",
    ).id

    ft["custom_area"] = backend.feature_type.upsert_feature_type(
        type_slug="custom_area",
        name="Custom Area",
        geometry_family="polygon",
    ).id

    # A raster layer's one feature, which points to its file.
    for slug, (name, _) in _LAYERS.items():
        ft[slug] = backend.feature_type.upsert_feature_type(
            type_slug=slug, name=name, geometry_family="polygon"
        ).id
    # Heat's hot season: one feature, no file, so not a layer of the map.
    ft["heat_season"] = backend.feature_type.upsert_feature_type(
        type_slug="heat_season", name="Heat season", geometry_family="polygon"
    ).id

    # Layer A walkability benchmark: the 25-city reference that
    # all_cities_walkability requires (and sp_walkability_index reads under
    # ``reference="benchmark"``).
    from ghsci.indicators.builtins.walkability_benchmark import (
        bootstrap_walkability_benchmark,
    )

    bootstrap_walkability_benchmark(backend)

    # ---- OSM + Network sources ------------------------------------
    # Resolved (preset defaults + user overrides merged) so a preset-backed OSM
    # source carries its preset's params AND provenance metadata.
    resolved_osm = resolve_source_selection(project_config.sources.osm)
    src["osm"] = backend.source_catalog.register_or_get_source(
        slot_name="osm",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader=project_config.sources.osm.loader,
        upstream_version="v1",
        preset_id=None,
        citation=_citation(resolved_osm.metadata),
        coverage=_coverage(resolved_osm.metadata),
        provenance=_provenance(resolved_osm.metadata),
    ).id
    # NetworkLoader is fully derived; register the slot so its upstream_loaders
    # declaration resolves and lineage records the source. Role "custom" because
    # the catalog enum has no first-class "network" entry — separate migration.
    src["network"] = backend.source_catalog.register_or_get_source(
        slot_name="network",
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader="network",
        upstream_version="v1",
        preset_id=None,
        citation=_derived_citation("Pedestrian network"),
    ).id

    # ---- Accessibility chain sources (sample_points/poi/open_space) ----
    for slot, title in (
        ("sample_points", "Sample points"),
        ("poi", "Points of interest"),
        ("open_space", "Public open space"),
    ):
        src[slot] = backend.source_catalog.register_or_get_source(
            slot_name=slot,
            provider="derived",
            storage_type="vector",
            # No first-class enum entry for these derived chain links downstream
            # of OSM; "custom" is the documented bucket until a future migration
            # extends the IntegrationRole enum.
            integration_role="custom",
            loader=slot,
            upstream_version="v1",
            preset_id=None,
            citation=_derived_citation(title),
        ).id

    # ---- Imagery layers (ADR 0019) ------------------------------------
    # Each layer loader's own row: every loader has one. They are not credited; the
    # credit for the imagery stays on ``greenness`` and ``urban_heat``, so no
    # project's credits depend on whether it has been run since the layers became
    # loaders. (A tile archive's own record lists every row's attribution, so it
    # gains these datasets' names; nothing reads that list.)
    for slug in LAYER_DATASETS:
        dataset = layer_dataset(
            slug,
            project_config.green_space.method
            if slug == "ndvi_year"
            else project_config.urban_heat.method,
        )
        src[slug] = backend.source_catalog.register_or_get_source(
            slot_name=slug,
            provider="derived",
            storage_type="raster",
            integration_role="custom",
            loader=slug,
            upstream_version="v1",
            preset_id=None,
            citation=_dataset_citation(dataset),
        ).id

    # ---- Green space imagery (ADR 0019) -------------------------------
    src["greenness"] = backend.source_catalog.register_or_get_source(
        slot_name="greenness",
        provider="derived",
        storage_type="raster",
        # no first-class enum entry, as for the other derived chain links
        integration_role="custom",
        loader="greenness",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Sentinel-2 L2A annual NDVI",
            # written once, and the scenes come from Earth Engine or Earth Search
            # by the project's method (ADR 0023): true of both
            "attribution": _SENTINEL2.attribution,
            "license": "Copernicus Sentinel data terms",
            "citations": [],
        },
    ).id

    # ---- The user's own polygons (only when configured; ADR 0020) --
    if project_config.custom_areas is not None:
        src["custom_areas"] = backend.source_catalog.register_or_get_source(
            slot_name="custom_areas",
            provider="derived",
            storage_type="vector",
            # no first-class enum entry, as for the other derived chain links
            integration_role="custom",
            loader="custom_areas",
            upstream_version="v1",
            preset_id=None,
            citation=_derived_citation(
                "Custom areas", "Supplied with the project configuration"
            ),
        ).id
    else:
        # No file left: the loader leaves the plan, so the areas of an earlier run
        # would stay current and keep their indicators scheduled, as GTFS stops
        # would below.
        backend.feature.retire_current_features_of_type("custom_area")

    # Heat's hot season, which every heat loader reads. Not credited, as the layers
    # above are not: the credit stays on ``urban_heat``.
    src["heat_season"] = backend.source_catalog.register_or_get_source(
        slot_name="heat_season",
        provider="derived",
        storage_type="raster",
        integration_role="custom",
        loader="heat_season",
        upstream_version="v1",
        preset_id=None,
        citation=_dataset_citation(
            HEAT_DATASETS[HEAT_METHOD_DATASETS[project_config.urban_heat.method][0]]
        ),
    ).id

    # ---- Urban heat imagery (every project; ADR 0019) -----------------
    src["urban_heat"] = backend.source_catalog.register_or_get_source(
        slot_name="urban_heat",
        provider="derived",
        storage_type="raster",
        integration_role="custom",
        loader="urban_heat",
        upstream_version="v1",
        preset_id=None,
        # one row; its credit follows the configured method (refreshed in place)
        citation=heat_citation(project_config.urban_heat.method),
    ).id

    # ---- GTFS source (only when configured) -----------------------
    if project_config.sources.gtfs:
        # Citation from the first entry's RESOLVED metadata (preset-backed
        # entries inherit the preset's provenance).
        gtfs_meta = resolve_source_selection(project_config.sources.gtfs[0]).metadata
        src["gtfs"] = backend.source_catalog.register_or_get_source(
            slot_name="gtfs",
            provider="derived",
            storage_type="gtfs",
            integration_role="gtfs",
            loader="gtfs",
            upstream_version="v1",
            preset_id=None,
            citation=_citation(gtfs_meta),
            coverage=_coverage(gtfs_meta),
            provenance=_provenance(gtfs_meta),
        ).id
    else:
        # No feed left: ``GtfsLoader`` leaves the plan, and nothing else writes
        # or retires its types, so the stops an earlier run ingested would stay
        # current — keeping the PT indicators schedulable and their reuse keys
        # unchanged over stops the project no longer has. Idempotent: once
        # retired, nothing is current and no generation moves.
        from ghsci.loaders.builtins.gtfs import GtfsLoader

        produced = GtfsLoader.__loader_spec__.produces_feature_types  # type: ignore[attr-defined]
        for type_slug in produced:
            backend.feature.retire_current_features_of_type(type_slug)

    # A method change: the other method's heat goes now, so a failed run of the new
    # one leaves none of it current.
    _retire_heat_of_other_method(backend, project_config.urban_heat.method)

    return Provisioned(feature_type_ids=ft, sources=src)


__all__ = [
    "EARTH_ENGINE_SENTINEL2",
    "EARTH_ENGINE_LANDSAT",
    "HEAT_DATASETS",
    "HEAT_METHOD_DATASETS",
    "LAYER_DATASETS",
    "heat_citation",
    "layer_dataset",
    "Dataset",
    "Provisioned",
    "provision_apply",
]
