from pydantic_settings import BaseSettings
from pydantic import Field
from pathlib import Path
from typing import Dict, Any

from ghsci.spatial.params import NetworkOptions, GridOptions, PopulationOptions

class UserConfig(BaseSettings):
    """User-editable settings loaded from YAML and env vars."""

    # Paths
    data_dir: Path = Field(default=Path("data"), title="Data directory", description="Root folder for input data.")
    output_dir: Path = Field(default=Path("output"), title="Output directory", description="Folder for generated outputs.")

    # OSM
    osm_dir: Path = Field(default=Path("osm"), title="OSM working directory", description="Folder for OSM extracts and intermediates.")
    osm_extract_file: Path = Field(default=Path("extract.pbf"), title="OSM extract file", description="Filename of the main OSM extract (within osm_dir).")
    osm_pois_file: Path = Field(default=Path("data/templates/osm_pois_definition.csv"), title="POI tags CSV", description="CSV with POI tag definitions.")

    # Region / scope
    region: str = Field(default="default", title="Region/schema", description="Name of the analysis region.")

    # Population
    population_density_dir: Path = Field(default=Path("data/population"), title="Population data directory", description="Folder containing population rasters.")
    population_density_file: str = Field(default="population_2025.tif", title="Population raster file", description="Default population raster filename (within population directory).")

    # Shared parameter namespaces for indicators (typed)
    network: Dict[str, Any] | NetworkOptions = Field(default_factory=NetworkOptions, title="Network parameters", description="Shared network parameters.")
    grid: Dict[str, Any] | GridOptions = Field(default_factory=GridOptions, title="Grid parameters", description="Shared grid parameters.")
    population: Dict[str, Any] | PopulationOptions = Field(default_factory=PopulationOptions, title="Population parameters", description="Shared population parameters.")

    # Per-indicator overrides keyed by indicator id
    indicators: Dict[str, Dict[str, Any]] = Field(default_factory=dict, title="Indicator overrides", description="Optional per-indicator parameter overrides.")

    def model_post_init(self, __context):
        """
        Make all directory path fields absolute, relative to the project root, if not already absolute.
        """
        # Compute project root relative to this file to avoid early CoreConfig instantiation
        project_root = Path(__file__).resolve().parents[3]

        # 1) Resolve base directories and standalone files relative to project root
        for field in [
            "data_dir", "output_dir", "osm_pois_file"
        ]:
            value = getattr(self, field)
            
            if not value.is_absolute():
                setattr(self, field, project_root / value)
        # 2) Resolve child directories relative to data_dir
        if not self.osm_dir.is_absolute():
            self.osm_dir = self.data_dir / self.osm_dir
        if not self.population_density_dir.is_absolute():
            self.population_density_dir = self.data_dir / self.population_density_dir

    def ensure_directories(self) -> None:
        """
        Ensure all required directories exist, creating them if needed.
        Only applies to directory fields, not files.
        """
        for field in [
            "data_dir", "output_dir", "osm_dir", "population_density_dir"
        ]:
            path = getattr(self, field)
            path.mkdir(parents=True, exist_ok=True)

    @property
    def osm_extract_path(self) -> Path:
        """Return the full path to the OSM extract file."""
        return self.osm_dir / self.osm_extract_file 

    @property
    def population_density_path(self) -> Path:
        """Return the full path to the default population raster file."""
        return self.population_density_dir / self.population_density_file