from pydantic_settings import BaseSettings
from pydantic import Field, BaseModel, field_serializer
from pathlib import Path
from typing import Literal

# Nested configuration models for better organization
class NetworkConfig(BaseModel):
    network_type: Literal["walk", "bike", "drive"] = Field(
        default="walk", 
        title="Network Type", 
        description="Transportation network type for routing analysis."
    )
    walk_speed_kmh: float = Field(
        default=5.0, 
        title="Walking Speed (km/h)", 
        description="Average walking speed for time-based calculations.",
        gt=0
    )
    max_travel_time_min: int = Field(
        default=15, 
        title="Max Travel Time (minutes)", 
        description="Maximum travel time threshold for accessibility analysis.",
        ge=1, le=180
    )
    max_distance_m: int = Field(
        default=50, 
        title="Max Distance (meters)", 
        description="Optional maximum distance limit for analysis.",
        ge=10
    )

class RasterConfig(BaseModel):
    cell_size_m: int = Field(
        default=100, 
        title="Cell Size (meters)", 
        description="Raster cell resolution for spatial analysis.",
        ge=1
    )
    origin: Literal["corner", "center"] = Field(
        default="corner", 
        title="Cell Origin", 
        description="Raster cell positioning reference point."
    )

class PopulationConfig(BaseModel):
    year: int = Field(
        default=2025, 
        title="Data Year", 
        description="Reference year for population data.",
        ge=1970, le=2100
    )
    resolution: Literal["3ss", "9ss"] = Field(
        default="3ss", 
        title="Spatial Resolution", 
        description="Arc-second resolution for population data."
    )
    dataset: Literal["GHS-POP"] = Field(
        default="GHS-POP", 
        title="Dataset", 
        description="Population dataset source identifier."
    )
    raster_file: str = Field(
        default="population_2025.tif", 
        title="Population Raster", 
        description="Population density raster file (GeoTIFF format)."
    )

class OSMConfig(BaseModel):
    extract_file: Path = Field(
        default=Path("extract.pbf"), 
        title="OSM Extract File", 
        description="OSM data extract filename (PBF format)."
    )
    pois_file: Path = Field(
        default=Path("osm_pois_definition.csv"), 
        title="POI Definition File", 
        description="CSV file defining Points of Interest categories and tags."
    )

class UserConfig(BaseSettings):
    """User-editable configuration for GHSCI analysis parameters."""

    # ========================================
    # REGION & SCOPE
    # ========================================
    region: str = Field(
        default="default", 
        title="Analysis Region", 
        description="Geographic region identifier for analysis scope."
    )

    # ========================================
    # NETWORK PARAMETERS
    # ========================================
    network: NetworkConfig = Field(
        default_factory=NetworkConfig, 
        title="Network Analysis", 
        description="Transportation network routing and accessibility parameters."
    )

    # ========================================
    # RASTER PARAMETERS
    # ========================================
    raster: RasterConfig = Field(
        default_factory=RasterConfig, 
        title="Raster Processing", 
        description="Spatial raster resolution and processing parameters."
    )

    # ========================================
    # POPULATION PROCESSING PARAMETERS
    # ========================================
    population_processing: PopulationConfig = Field(
        default_factory=PopulationConfig, 
        title="Population Analysis", 
        description="Population data processing and analysis parameters."
    )

    # ========================================
    # OSM CONFIGURATION
    # ========================================
    osm: OSMConfig = Field(
        default_factory=OSMConfig, 
        title="OpenStreetMap Data", 
        description="OSM data files and POI definitions."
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
        settings.core.output_dir.mkdir(parents=True, exist_ok=True)
        settings.core.osm_dir.mkdir(parents=True, exist_ok=True)
        settings.core.population_dir.mkdir(parents=True, exist_ok=True)

    @property
    def osm_extract_path(self) -> Path:
        """Return the full path to the OSM extract file."""
        from ghsci.settings import get_settings
        settings = get_settings()
        return settings.core.osm_dir / self.osm.extract_file 

    @property
    def population_density_path(self) -> Path:
        """Return the full path to the default population raster file."""
        from ghsci.settings import get_settings
        settings = get_settings()
        return settings.core.population_dir / self.population_processing.raster_file

    @field_serializer('osm')
    def serialize_osm_config(self, value: OSMConfig) -> dict:
        """Convert OSMConfig to dict for JSON schema generation."""
        return {
            'extract_file': str(value.extract_file),
            'pois_file': str(value.pois_file)
        }