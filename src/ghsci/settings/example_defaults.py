"""
Example project configuration and initialization.

This module provides default configuration for the example project that users can
explore to understand the application's capabilities.
"""

import os
import uuid
from pathlib import Path
from typing import Any, Dict

from .loader import get_projects_root

EXAMPLE_PROJECT_NAME = "example"


def get_example_config() -> Dict[str, Any]:
    """
    Get the default configuration for the example project.

    Returns:
        Dictionary containing the complete configuration for Las Palmas example project
    """
    return {
        "region": {
            "name": "Las Palmas",
            "type": "file",
            "file": "data/regions/example_las_palmas_region.geojson",
        },
        "osm": {
            "type": "file",
            "file": "data/osm/example_las_palmas_2023_osm_20230221.pbf",
        },
        "population": {
            "type": "file",
            "file": "data/population/example_las_palmas_population.tif",
        },
        "pois": {"type": "file", "file": "data/pois/osm_destination_definitions.csv"},
        "network": {
            "network_type": "walk",
            "walk_speed_kmh": 5.0,
            "max_travel_time_min": 15,
            "max_distance_m": 50,
        },
        "raster": {"cell_size_m": 100, "origin": "corner"},
    }


def get_example_pois_csv_content() -> str:
    """
    Get the default POI definitions CSV content for the example project.

    Returns:
        String containing CSV content with sample POI definitions
    """
    return """key,value
amenity,restaurant
amenity,cafe
amenity,school
amenity,hospital
amenity,pharmacy
amenity,bank
amenity,post_office
leisure,park
leisure,playground
shop,supermarket
shop,clothes
shop,shoes
tourism,hotel
tourism,attraction
office,company
building,commercial
building,residential
"""


def initialize_example_project() -> bool:
    """
    Initialize the example project if it doesn't exist.

    Creates the project directory structure, configuration file, and copies
    actual Las Palmas data files for the example project.

    Returns:
        True if project was created, False if it already existed
    """
    projects_root = get_projects_root()
    example_dir = projects_root / EXAMPLE_PROJECT_NAME

    # Check if example project already exists
    if example_dir.exists():
        return False

    try:
        # Get the data directory from core config
        from . import get_settings

        settings = get_settings()
        data_dir_root = settings.core.data_dir

        # Create project directory structure
        data_dir = example_dir / "data"
        (data_dir / "osm").mkdir(parents=True, exist_ok=True)
        (data_dir / "population").mkdir(parents=True, exist_ok=True)
        (data_dir / "regions").mkdir(parents=True, exist_ok=True)
        (data_dir / "pois").mkdir(parents=True, exist_ok=True)
        (example_dir / "output").mkdir(parents=True, exist_ok=True)

        # Copy actual data files from data directory
        import shutil

        # Copy OSM extract
        osm_source = data_dir_root / "osm" / "example_las_palmas_2023_osm_20230221.pbf"
        osm_dest = data_dir / "osm" / "example_las_palmas_2023_osm_20230221.pbf"
        if osm_source.exists():
            shutil.copy2(osm_source, osm_dest)

        # Copy population raster
        pop_source = data_dir_root / "population" / "example_las_palmas_population.tif"
        pop_dest = data_dir / "population" / "example_las_palmas_population.tif"
        if pop_source.exists():
            shutil.copy2(pop_source, pop_dest)

        # Copy region boundary
        region_source = data_dir_root / "regions" / "example_las_palmas_region.geojson"
        region_dest = data_dir / "regions" / "example_las_palmas_region.geojson"
        if region_source.exists():
            shutil.copy2(region_source, region_dest)

        # Copy POI definitions
        pois_source = data_dir_root / "pois" / "osm_destination_definitions.csv"
        pois_dest = data_dir / "pois" / "osm_destination_definitions.csv"
        if pois_source.exists():
            shutil.copy2(pois_source, pois_dest)
        else:
            # Fallback to sample content if source doesn't exist
            pois_dest.write_text(get_example_pois_csv_content())

        # Write config.yaml
        config_path = example_dir / "config.yaml"
        config_content = get_example_config()

        import yaml

        config_path.write_text(
            yaml.safe_dump(config_content, sort_keys=False, allow_unicode=True)
        )

        # Create README.md
        readme_content = """# Example Project - Las Palmas

This is an example project demonstrating the GHSCI application capabilities using Las Palmas data.

## Data Files Included

This example project comes pre-populated with actual Las Palmas data:

### OSM Data
- **File**: `data/osm/example_las_palmas_2023_osm_20230221.pbf`
- **Description**: OpenStreetMap extract for Las Palmas (2023)
- **Source**: Pre-loaded for demonstration

### Population Data
- **File**: `data/population/example_las_palmas_population.tif`
- **Description**: Population density raster for Las Palmas
- **Format**: GeoTIFF (.tif)

### Region Boundary
- **File**: `data/regions/example_las_palmas_region.geojson`
- **Description**: Administrative boundary of Las Palmas
- **Format**: GeoJSON

### POI Definitions
- **File**: `data/pois/osm_destination_definitions.csv`
- **Description**: Points of Interest categories and OSM tags
- **Format**: CSV with 'key' and 'value' columns

## Getting Started

1. Open the project in the GHSCI application
2. The project is ready to use with pre-loaded Las Palmas data
3. Configure any additional settings as needed
4. Run spatial analysis and explore the results

## Project Structure

```
example/
├── config.yaml              # Project configuration
├── README.md                # This file
├── data/
│   ├── osm/
│   │   └── example_las_palmas_2023_osm_20230221.pbf  # OSM extract (pre-loaded)
│   ├── population/
│   │   └── example_las_palmas_population.tif  # Population raster (pre-loaded)
│   ├── regions/
│   │   └── example_las_palmas_region.geojson  # Region boundary (pre-loaded)
│   └── pois/
│       └── osm_destination_definitions.csv # POI definitions (pre-loaded)
└── output/                  # Analysis results will be saved here
```

## Configuration

The project is pre-configured with reasonable defaults for Las Palmas:
- Walking network analysis (5 km/h speed, 15 min max travel time)
- 100m raster cell size
- Comprehensive POI categories for urban analysis

You can modify these settings through the application's settings interface.

## Ready to Use!

This example project is fully functional and ready for immediate use. No additional data files are required.
"""

        readme_path = example_dir / "README.md"
        readme_path.write_text(readme_content)

        # Ensure a corresponding DB row exists (idempotent)
        try:
            from ghsci.spatial.storage.connection_manager import (
                configure_connection,
                execute,
                execute_write,
            )

            from .core_config import CoreConfig
            from .loader import get_project_id_by_name, set_active_project

            core = CoreConfig()
            configure_connection(
                "projects",
                db_url=str(core.db_url),
                max_memory="2GB",
                threads=2,
                auto_load_spatial=True,
            )

            example_id = get_project_id_by_name(EXAMPLE_PROJECT_NAME)
            if not example_id:
                example_id = str(uuid.uuid4())
                execute_write(
                    """
                    INSERT INTO projects (id, name, description, created_at)
                    VALUES (?, ?, ?, now())
                    """,
                    (
                        example_id,
                        EXAMPLE_PROJECT_NAME,
                        "Example project (Las Palmas)",
                    ),
                    name="projects",
                )
            set_active_project(example_id)
        except Exception as e:
            print(f"WARNING: Failed to create DB entry for example project: {e}")

        return True

    except Exception as e:
        # Log error but don't fail the application startup
        import logging

        logging.getLogger(__name__).error(f"Failed to initialize example project: {e}")
        return False
