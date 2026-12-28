"""The datasets the imagery layers and urban heat read: their credits, licences and
publishers, for the source rows, the Data page and the data credits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ghsci.loaders.pins import URBAN_HEAT_DATASETS
from ghsci.settings.green_space import EARTH_ENGINE_METHODS


@dataclass(frozen=True)
class Dataset:
    """A dataset a step reads: its name, credit and licence (for a layer loader,
    what its source row says), and who publishes it where, for the Data page."""

    title: str
    attribution: str
    licence: str
    provider: str
    """Its publisher, then the service it is read through (``X, through Y``)."""
    url: str
    name: str
    """What the Data page calls it: shorter than ``title``, which names the product."""
    resolution_m: int | None = None
    release: str | None = None
    """The edition, where the run does not record one."""
    describes: str | None = None
    """The year the data is about, where the run does not record one."""
    citations: tuple[str, ...] = ()
    """The works its publisher asks to cite, with their DOIs."""
    credit: str | None = None
    """The line its licence asks a figure to carry; None where a citation is all."""


_SENTINEL2 = Dataset(
    title="Sentinel-2 L2A",
    attribution="Contains modified Copernicus Sentinel data",
    licence="Copernicus Sentinel data terms",
    provider="ESA Copernicus, through Earth Search (Element 84)",
    url="https://doi.org/10.5270/S2_-znk9xsj",
    name="Sentinel-2 L2A",
    resolution_m=10,
    release="Collection 1",
    citations=(
        "European Space Agency (2022). Sentinel-2 MSI Level-2A BOA Reflectance. "
        "https://doi.org/10.5270/S2_-znk9xsj",
    ),
    credit="Contains modified Copernicus Sentinel data",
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
    name="Sentinel-2 L2A",
    resolution_m=10,
    release="Harmonized collection",
    credit=_SENTINEL2.credit,
)
#: Landsat's surface temperature (Level-2) and its top of atmosphere, from Level-1.
_LANDSAT_CITATIONS = (
    "Earth Resources Observation and Science (EROS) Center (2013). Landsat 8-9 "
    "Operational Land Imager / Thermal Infrared Sensor Level-2, Collection 2. "
    "U.S. Geological Survey. https://doi.org/10.5066/P9OGBGM6",
    "Earth Resources Observation and Science (EROS) Center (2013). Landsat 8-9 "
    "Operational Land Imager / Thermal Infrared Sensor Level-1, Collection 2. "
    "U.S. Geological Survey. https://doi.org/10.5066/P975CC9B",
)
_LANDSAT = Dataset(
    title="Landsat 8 Collection 2 (Level-2 and top of atmosphere)",
    attribution="Landsat 8 courtesy of the U.S. Geological Survey",
    licence="Public domain (USGS)",
    provider="U.S. Geological Survey, through Microsoft Planetary Computer and USGS M2M",
    url="https://planetarycomputer.microsoft.com/dataset/landsat-c2-l2",
    name="Landsat 8 Collection 2",
    resolution_m=30,
    citations=_LANDSAT_CITATIONS,
    credit="Landsat 8 courtesy of the U.S. Geological Survey",
)
#: The hot season's Landsat under ``legacy_ee``: legacy's two Tier 1 collections.
EARTH_ENGINE_LANDSAT = Dataset(
    title="Landsat 8 Collection 2 Tier 1 (Level-2 and top of atmosphere)",
    attribution=_LANDSAT.attribution,
    licence=_LANDSAT.licence,
    provider="U.S. Geological Survey, through Google Earth Engine",
    url="https://developers.google.com/earth-engine/datasets/catalog/"
    "LANDSAT_LC08_C02_T1_L2",
    name="Landsat 8 Collection 2",
    resolution_m=30,
    release="Tier 1",
    citations=_LANDSAT_CITATIONS,
    credit="Landsat 8 courtesy of the U.S. Geological Survey",
)
#: The raster layers, each a loader of its own: its feature type's name, then the
#: dataset it reads.
LAYERS = {
    "ndvi_year": ("NDVI, year", _SENTINEL2),
    "landsat_hot_season": ("Surface temperature, hot season", _LANDSAT),
    "s2_hot_season": ("Vegetation and built-up, hot season", _SENTINEL2),
}
#: What urban heat reads besides the composites' scenes, for the Data page and the
#: ``urban_heat`` credit, by key. Titles are the pins' names (``loaders.pins``), so the
#: page and a pin's error say the same; credit, licence and DOI are the ones each
#: dataset's publisher states.
_WORLDPOP_TERMS = "CC BY 4.0"
_MODIS_CITATIONS = (
    "Wan Z., Hook S., Hulley G. (2021). MODIS/Terra Land Surface "
    "Temperature/Emissivity Daily L3 Global 1km SIN Grid V061. NASA Land Processes "
    "Distributed Active Archive Center. https://doi.org/10.5067/MODIS/MOD11A1.061",
)
_GUHVI = "projects/ee-global-indicators/assets/GUHVI"
HEAT_DATASETS: dict[str, Dataset] = {
    "modis": Dataset(
        title="MODIS Terra land surface temperature (MOD11A1 v6.1)",
        attribution="MOD11A1 v6.1 (Wan, Hook and Hulley; NASA LP DAAC)",
        licence="No restrictions (NASA Earth science data policy)",
        provider="NASA LP DAAC, through Microsoft Planetary Computer",
        url="https://planetarycomputer.microsoft.com/dataset/modis-11A1-061",
        name="MODIS land surface temperature",
        resolution_m=1000,
        release="MOD11A1 v6.1",
        citations=_MODIS_CITATIONS,
    ),
    "modis_ee": Dataset(
        title="MODIS Terra land surface temperature (MOD11A1 v6.1)",
        attribution="MOD11A1 v6.1 (Wan, Hook and Hulley; NASA LP DAAC)",
        licence="No restrictions (NASA Earth science data policy)",
        provider="NASA LP DAAC, through Google Earth Engine",
        url="https://developers.google.com/earth-engine/datasets/catalog/MODIS_061_MOD11A1",
        name="MODIS land surface temperature",
        resolution_m=1000,
        release="MOD11A1 v6.1",
        citations=_MODIS_CITATIONS,
    ),
    "lcz": Dataset(
        title=URBAN_HEAT_DATASETS["lcz"],
        attribution="Global LCZ map v3 (Demuzere et al., 2022)",
        licence="CC BY 4.0",
        provider="Demuzere et al., through Zenodo",
        url="https://doi.org/10.5281/zenodo.8419340",
        name="Local climate zones",
        resolution_m=100,
        citations=(
            "Demuzere M., Kittner J., Martilli A., Mills G., Moede C., Stewart I. D., "
            "van Vliet J., Bechtel B. (2023). Global map of Local Climate Zones, "
            "version 3.0.0. Zenodo. https://doi.org/10.5281/zenodo.8419340",
        ),
    ),
    "lcz_ee": Dataset(
        title=URBAN_HEAT_DATASETS["lcz"],
        attribution="Global LCZ map (Demuzere et al., 2022)",
        licence="CC BY 4.0",
        provider="Demuzere et al., through Google Earth Engine",
        url="https://developers.google.com/earth-engine/datasets/catalog/"
        "RUB_RUBCLIM_LCZ_global_lcz_map_latest",
        name="Local climate zones",
        resolution_m=100,
        describes="2018",
        citations=(
            "Demuzere M., Kittner J., Martilli A., Mills G., Moede C., Stewart I. D., "
            "van Vliet J., Bechtel B. (2022). A global map of local climate zones to "
            "support earth system modelling and urban-scale environmental science. "
            "Earth System Science Data 14(8): 3835-3873. "
            "https://doi.org/10.5194/essd-14-3835-2022",
        ),
    ),
    "worldpop_age": Dataset(
        title=URBAN_HEAT_DATASETS["age_structure"],
        attribution="WorldPop R2025A age structure (WorldPop, University of Southampton)",
        licence=_WORLDPOP_TERMS,
        provider="WorldPop, University of Southampton",
        url="https://doi.org/10.5258/SOTON/WP00842",
        name="WorldPop age structure",
        resolution_m=1000,
        citations=(
            "Bondarenko M., Priyatikanto R., Tejedor Garavito N., Zhang W., "
            "McKeen T., Cunningham A., Woods T., Hilton J., Cihan D., Nosatiuk B., "
            "Brinkhoff T., Tatem A., Sorichetta A. (2025). Estimates of 2015-2030 "
            "total number of people per grid square broken down by gender and age "
            "groupings at a resolution of 30 arc, R2025A version v1. University of "
            "Southampton. https://doi.org/10.5258/SOTON/WP00842",
        ),
    ),
    "worldpop_ee": Dataset(
        title=URBAN_HEAT_DATASETS["age_structure"],
        attribution="WorldPop Global Project age and sex structures, 100 m, "
        "constrained, unadjusted (WorldPop, University of Southampton)",
        licence=_WORLDPOP_TERMS,
        provider="WorldPop, through Google Earth Engine",
        url="https://developers.google.com/earth-engine/datasets/catalog/"
        "WorldPop_GP_100m_pop_age_sex_cons_unadj",
        name="WorldPop age structure",
        resolution_m=100,
        citations=(
            "WorldPop. https://www.worldpop.org",
            "Sorichetta A., Hornby G. M., Stevens F. R., Gaughan A. E., Linard C., "
            "Tatem A. J. (2015). High-resolution gridded population datasets for "
            "Latin America and the Caribbean in 2010, 2015, and 2020. Scientific "
            "Data 2: 150045. https://doi.org/10.1038/sdata.2015.45",
        ),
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
        name="Global Gridded Relative Deprivation Index (GRDI)",
        resolution_m=1000,
        citations=(
            "Center for International Earth Science Information Network (CIESIN), "
            "Columbia University (2022). Global Gridded Relative Deprivation Index "
            "(GRDI), Version 1. NASA Socioeconomic Data and Applications Center "
            "(SEDAC). https://doi.org/10.7927/3xxe-ap97",
        ),
        credit="SHDI after Global Data Lab",
    ),
    "water": Dataset(
        title=URBAN_HEAT_DATASETS["water"],
        attribution="© OpenStreetMap contributors",
        licence="ODbL 1.0",
        provider="OpenStreetMap, through osmdata.openstreetmap.de",
        url="https://osmdata.openstreetmap.de/data/water-polygons.html",
        name="OpenStreetMap water polygons",
        credit="© OpenStreetMap contributors",
    ),
    # legacy's own copies, a third party's: their terms are not stated
    "guhvi": Dataset(
        title=URBAN_HEAT_DATASETS["heat_assets"],
        attribution="GUHVI assets of the ee-global-indicators Earth Engine project "
        "(SHDI after Global Data Lab; coastlines © OpenStreetMap contributors)",
        licence="Not stated by the asset owner; Global Data Lab terms; ODbL 1.0",
        provider="ee-global-indicators, through Google Earth Engine",
        url=f"https://code.earthengine.google.com/?asset={_GUHVI}",
        name="Human development, infant mortality, coastlines (GUHVI)",
        credit="SHDI after Global Data Lab; coastlines © OpenStreetMap contributors",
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
    slug: dataset for slug, (_, dataset) in LAYERS.items()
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


def dataset_citation(d: Dataset) -> dict[str, Any]:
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


__all__ = [
    "EARTH_ENGINE_LANDSAT",
    "EARTH_ENGINE_SENTINEL2",
    "HEAT_DATASETS",
    "HEAT_METHOD_DATASETS",
    "LAYERS",
    "LAYER_DATASETS",
    "Dataset",
    "dataset_citation",
    "heat_citation",
    "layer_dataset",
]
