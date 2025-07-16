from pydantic_settings import BaseSettings
from pydantic import Field
from pathlib import Path
from .core_config import CoreConfig

class Config(BaseSettings):
    """
    Main configuration settings. These fields are loaded from config.yaml and validated.
    UI hints (title, description) are provided for schema-driven interfaces.
    Environment variable overrides are supported.
    """
    data_dir: Path = Field(default=Path("data"), title="Data Directory", description="Where raw inputs live.")  
    output_dir: Path = Field(default=Path("output"), title="Output Directory", description="Where results are written.") 
    osm_dir: Path = Field(default=Path("osm"), title="OSM Directory", description="Where OSM extracts are stored.")  
    osm_extract_file: Path = Field(default=Path("extract.pbf"), title="OSM Extract Filename", description="OSM extract filename.") 

    def model_post_init(self, __context):
        """
        Make all directory path fields absolute, relative to the project root, if not already absolute.
        """
        project_root = CoreConfig.PROJECT_ROOT

        for field in [
            "data_dir", "output_dir"
        ]:
            value = getattr(self, field)
            
            if not value.is_absolute():
                setattr(self, field, project_root / value)
        # Special handling for osm_dir
        if not self.osm_dir.is_absolute():
            self.osm_dir = self.data_dir / self.osm_dir

    def ensure_directories(self) -> None:
        """
        Ensure all required directories exist, creating them if needed.
        Only applies to directory fields, not files.
        """
        for field in [
            "data_dir", "output_dir", "osm_dir"
        ]:
            path = getattr(self, field)
            path.mkdir(parents=True, exist_ok=True)

    @property
    def osm_extract_path(self) -> Path:
        """Return the full path to the OSM extract file."""
        return self.osm_dir / self.osm_extract_file 