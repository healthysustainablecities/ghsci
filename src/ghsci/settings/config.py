from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, field_serializer
from pydantic_settings import BaseSettings

# Nested configuration models for better organization


class BaseRegion(BaseModel):
    name: str = Field(
        default="default",
        title="Region Name",
        description="Geographic region identifier for analysis scope.",
    )


class BoundsRegion(BaseRegion):
    type: Literal["bounds"] = Field(
        default="bounds",
        title="Region Type",
        description="Region defined by bounding box.",
    )
    bounds: list[float] = Field(
        default_factory=lambda: [0.0, 0.0, 1.0, 1.0],
        title="Region Bounds",
        description="[min_lon, min_lat, max_lon, max_lat] in decimal degrees.",
        min_length=4,
        max_length=4,
    )
    crs: str = Field(
        default="EPSG:4326",
        title="Coordinate Reference System",
        description="CRS used when bounds are provided.",
    )


class FileRegion(BaseRegion):
    type: Literal["file"] = Field(
        default="file",
        title="Region Type",
        description="Region defined by a polygon file on the server.",
    )
    file: str = Field(
        default="",
        title="Region File (server path)",
        description="Path to a polygon vector file on the server (e.g., GeoJSON, GPKG).",
        min_length=1,
    )


class PlaceRegion(BaseRegion):
    type: Literal["place"] = Field(
        default="place",
        title="Region Type",
        description="Region defined by a place name resolved via OSM geocoder.",
    )
    place: str = Field(
        default="Turin, Italy",
        title="Place",
        description="A place name resolved via OSM geocoder (e.g., 'Turin, Italy').",
        min_length=1,
    )


class NetworkConfig(BaseModel):
    network_type: Literal["walk", "bike", "drive"] = Field(
        default="walk",
        title="Network Type",
        description="Transportation network type for routing analysis.",
    )
    walk_speed_kmh: float = Field(
        default=5.0,
        title="Walking Speed (km/h)",
        description="Average walking speed for time-based calculations.",
        gt=0,
    )
    max_travel_time_min: int = Field(
        default=15,
        title="Max Travel Time (minutes)",
        description="Maximum travel time threshold for accessibility analysis.",
        ge=1,
        le=180,
    )
    max_distance_m: int = Field(
        default=50,
        title="Max Distance (meters)",
        description="Optional maximum distance limit for analysis.",
        ge=10,
    )


class RasterConfig(BaseModel):
    cell_size_m: int = Field(
        default=100,
        title="Cell Size (meters)",
        description="Raster cell resolution for spatial analysis.",
        ge=1,
    )
    origin: Literal["corner", "center"] = Field(
        default="corner",
        title="Cell Origin",
        description="Raster cell positioning reference point.",
    )


class BasePopulationSource(BaseModel):
    """Base class for population data sources."""

    pass


class GHSPOPProvider(BasePopulationSource):
    type: Literal["ghspop"] = Field(
        default="ghspop",
        title="Population Source Type",
        description="Population data source type.",
    )
    year: int = Field(
        default=2025,
        ge=1970,
        le=2025,
        title="Data Year",
        description="Reference year for GHSPOP data.",
    )
    resolution: Literal["3ss", "9ss"] = Field(
        default="3ss",
        title="Resolution",
        description="Arc-second resolution (3ss = ~100m, 9ss = ~300m).",
    )


class CustomFilePopulation(BasePopulationSource):
    type: Literal["file"] = Field(
        default="file",
        title="Population Source Type",
        description="Population data source type.",
    )
    file: str = Field(
        default="",
        title="Population File",
        description="Path to custom population density raster (GeoTIFF format).",
    )


PopulationSourceConfig = Annotated[
    Union[GHSPOPProvider, CustomFilePopulation], Field(discriminator="type")
]


# Flattened population: directly use discriminated union at top-level
PopulationConfig = PopulationSourceConfig


class BaseOSMSource(BaseModel):
    """Base class for OSM data sources."""

    pass


class OSMFileSource(BaseOSMSource):
    type: Literal["file"] = Field(
        default="file",
        title="OSM Source Type",
        description="OSM data source type.",
    )
    file: str = Field(
        default="extract.pbf",
        title="OSM File",
        description="OSM data extract filename (PBF format).",
    )


class OSMOverpassSource(BaseOSMSource):
    type: Literal["overpass"] = Field(
        default="overpass",
        title="OSM Source Type",
        description="Downloads OSM data via Overpass API using region configuration.",
    )


OSMSourceConfig = Annotated[
    Union[OSMFileSource, OSMOverpassSource], Field(discriminator="type")
]


# Flattened OSM: directly use discriminated union at top-level
OSMConfig = OSMSourceConfig


class BasePOIsSource(BaseModel):
    """Base class for POIs data sources."""

    pass


class POIsFileSource(BasePOIsSource):
    type: Literal["file"] = Field(
        default="file",
        title="POIs Source Type",
        description="POIs data source type.",
    )
    file: str = Field(
        default="osm_pois_definition.csv",
        title="POIs File",
        description="CSV file defining Points of Interest categories and tags.",
    )


POIsSourceConfig = Annotated[Union[POIsFileSource], Field(discriminator="type")]


# Flattened POIs: directly use discriminated union at top-level
POIsConfig = POIsSourceConfig


class UserConfig(BaseSettings):
    # ========================================
    # REGION & SCOPE
    # ========================================
    region: Annotated[
        Union[BoundsRegion, FileRegion, PlaceRegion],
        Field(discriminator="type"),
    ] = Field(
        default_factory=PlaceRegion,
        title="Region",
        description="Geographic region configuration including bounds and coordinate system.",
    )

    # ========================================
    # OSM CONFIGURATION
    # ========================================
    osm: OSMConfig = Field(
        default_factory=OSMOverpassSource,
        title="OpenStreetMap Data",
        description="OSM data extract files for spatial analysis.",
    )

    # ========================================
    # POI CONFIGURATION
    # ========================================
    pois: POIsConfig = Field(
        default_factory=POIsFileSource,
        title="Points of Interest",
        description="POI definition files for interest point analysis.",
    )

    # ========================================
    # POPULATION PROCESSING PARAMETERS
    # ========================================
    population: PopulationSourceConfig = Field(
        default_factory=GHSPOPProvider,
        title="Population Data",
        description="Population data processing.",
    )

    # ========================================
    # NETWORK PARAMETERS
    # ========================================
    network: NetworkConfig = Field(
        default_factory=NetworkConfig,
        title="Network Analysis",
        description="Transportation network routing and accessibility parameters.",
    )

    # ========================================
    # RASTER PARAMETERS
    # ========================================
    raster: RasterConfig = Field(
        default_factory=RasterConfig,
        title="Raster Processing",
        description="Spatial raster resolution and processing parameters.",
    )

    # ========================================
    # COORDINATE REFERENCE SYSTEM
    # ========================================
    crs: str = Field(
        default="EPSG:4326",
        title="Project CRS",
        description="Coordinate Reference System for all spatial operations. All layers will be transformed to this CRS.",
    )

    def model_post_init(self, __context):
        """
        Make all directory path fields absolute, relative to the project root, if not already absolute.
        """
        # Compute project root relative to this file to avoid early CoreConfig instantiation
        project_root = Path(__file__).resolve().parents[3]

        # 1) Resolve base directories and standalone files relative to project root
        for field in []:
            value = getattr(self, field)

            if not value.is_absolute():
                setattr(self, field, project_root / value)
        # 2) Resolve child directories relative to data_dir (now from CoreConfig)
        # Note: These will be resolved when ensure_directories is called

    def ensure_directories(self) -> None:
        """
        Ensure all required directories exist, creating them if needed.
        Only applies to directory fields, not files.
        """
        # Import here to avoid circular import
        from ghsci.settings import get_settings

        settings = get_settings()

        # Core directories (from CoreConfig)
        settings.core.data_dir.mkdir(parents=True, exist_ok=True)
        # Note: output_dir is now project-specific and created when needed
        settings.core.osm_dir.mkdir(parents=True, exist_ok=True)
        settings.core.population_dir.mkdir(parents=True, exist_ok=True)

    @property
    def osm_extract_path(self) -> Path:
        """Return the full path to the OSM extract file."""
        from ghsci.settings import get_settings

        settings = get_settings()
        # Handle nested OSM source structure
        if hasattr(self.osm, "file"):
            return settings.core.osm_dir / self.osm.file
        else:
            # For overpass-based sources, return a default path
            return settings.core.osm_dir / "extract.pbf"

    @property
    def population_density_path(self) -> Path:
        """Return the full path to the default population raster file."""
        from ghsci.settings import get_settings

        settings = get_settings()
        # Handle nested population source structure
        if hasattr(self.population, "file"):
            return settings.core.population_dir / self.population.file
        else:
            # For provider-based sources, return a default path
            return settings.core.population_dir / "population.tif"
