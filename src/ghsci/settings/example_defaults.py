"""Example project configuration and initialization.

This module provides default configuration for the example project that users can
explore to understand the application's capabilities.
"""

import logging
import os
import uuid
from pathlib import Path
from typing import Any, Dict

from .loader import get_projects_root

logger = logging.getLogger(__name__)

EXAMPLE_PROJECT_NAME = "example"


def is_example_project(name: str) -> bool:
    """Return True if the given project name is the built-in example project."""
    try:
        return (name or "").strip().lower() == EXAMPLE_PROJECT_NAME
    except Exception:
        return False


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
            "file": "data/population/GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif",
        },
        "pois": {"type": "file", "file": "data/pois/osm_destination_definitions.csv"},
        "network": {
            "type": "service",
            "service_url": "osmnx",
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


def ensure_example_data(example_dir: Path) -> dict:
    """Ensure example project's data files and folders exist by copying from repo-level data.

    Idempotent: creates missing directories and copies only if destination files are missing.

    Returns a summary dict with copied/existing counts for basic diagnostics.
    """
    summary = {"copied": [], "existing": []}
    # Get the data directory from core config
    from . import get_settings

    settings = get_settings()
    data_dir_root = settings.core.data_dir

    # Create project directory structure (idempotent)
    data_dir = example_dir / "data"
    (data_dir / "osm").mkdir(parents=True, exist_ok=True)
    (data_dir / "population").mkdir(parents=True, exist_ok=True)
    (data_dir / "regions").mkdir(parents=True, exist_ok=True)
    (data_dir / "pois").mkdir(parents=True, exist_ok=True)
    (example_dir / "output").mkdir(parents=True, exist_ok=True)

    import shutil

    # OSM extract
    osm_filename = "example_las_palmas_2023_osm_20230221.pbf"
    osm_source = data_dir_root / "osm" / osm_filename
    osm_dest = data_dir / "osm" / osm_filename
    if osm_source.exists() and not osm_dest.exists():
        shutil.copy2(osm_source, osm_dest)
        summary["copied"].append(str(osm_dest))
    else:
        summary["existing"].append(str(osm_dest))

    # Population raster: prefer modern filename, fallback to legacy
    modern_pop = "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif"
    legacy_pop = "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif"
    pop_source = None
    if (data_dir_root / "population" / modern_pop).exists():
        pop_source = data_dir_root / "population" / modern_pop
        pop_dest = data_dir / "population" / modern_pop
    else:
        pop_source = data_dir_root / "population" / legacy_pop
        pop_dest = data_dir / "population" / legacy_pop

    if pop_source.exists() and not pop_dest.exists():
        shutil.copy2(pop_source, pop_dest)

        summary["copied"].append(str(pop_dest))
    else:
        summary["existing"].append(str(pop_dest))

    # Region boundary
    region_filename = "example_las_palmas_region.geojson"
    region_source = data_dir_root / "regions" / region_filename
    region_dest = data_dir / "regions" / region_filename
    if region_source.exists() and not region_dest.exists():
        shutil.copy2(region_source, region_dest)

        summary["copied"].append(str(region_dest))
    else:
        summary["existing"].append(str(region_dest))

    # POI definitions (fallback to embedded CSV if source missing)
    pois_filename = "osm_destination_definitions.csv"
    pois_source = data_dir_root / "pois" / pois_filename
    pois_dest = data_dir / "pois" / pois_filename
    if pois_source.exists() and not pois_dest.exists():
        shutil.copy2(pois_source, pois_dest)

        summary["copied"].append(str(pois_dest))
    elif not pois_dest.exists():
        pois_dest.write_text(get_example_pois_csv_content())

        summary["copied"].append(str(pois_dest))
    else:
        summary["existing"].append(str(pois_dest))

    return summary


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

    # Create/ensure filesystem structure exists and data files are present
    try:
        ensure_example_data(example_dir)

        # Write config.yaml
        config_path = example_dir / "config.yaml"
        config_content = get_example_config()

        from ghsci.utils.yaml_formatter import write_config_yaml

        if not config_path.exists():
            write_config_yaml(config_path, config_content, add_blank_lines=True)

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
- **File**: `data/population/GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif`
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
│   │   └── GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif  # Population raster (pre-loaded)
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
        if not readme_path.exists():
            readme_path.write_text(readme_content)

        # Ensure a corresponding DB row exists (idempotent)
        from ghsci.db.conn import execute_write

        from .loader import (
            get_active_project,
            get_project_id_by_name,
            set_active_project,
        )

        # Try to get existing project ID
        example_id = None
        try:
            example_id = get_project_id_by_name(EXAMPLE_PROJECT_NAME)
            if example_id:
                logger.info(f"Example project already exists with ID: {example_id}")
        except Exception as e:
            logger.warning(
                f"Could not query existing project (will attempt UPSERT): {e}"
            )

        # Use UPSERT to handle both new creation and existing project
        if not example_id:
            example_id = str(uuid.uuid4())
            try:
                execute_write(
                    """
                    INSERT INTO projects (id, name, description, created_at)
                    VALUES (?, ?, ?, now())
                    ON CONFLICT (name) DO NOTHING
                    """,
                    (
                        example_id,
                        EXAMPLE_PROJECT_NAME,
                        "Example project (Las Palmas)",
                    ),
                )
                logger.info(f"Example project created with ID: {example_id}")
            except Exception as e:
                logger.warning(
                    f"UPSERT failed, attempting to retrieve existing project: {e}"
                )

            # Retrieve the actual ID after UPSERT (in case conflict occurred)
            try:
                example_id = get_project_id_by_name(EXAMPLE_PROJECT_NAME)
                if not example_id:
                    logger.error("Failed to retrieve example project ID after UPSERT")
            except Exception as e:
                logger.error(f"Failed to retrieve example project ID: {e}")

        # Set active project only if no active project is currently configured
        if example_id:
            try:
                current_active = get_active_project()
                if not current_active:
                    set_active_project(example_id)
                    logger.info(f"Set example project as active: {example_id}")
                else:
                    logger.info(f"Active project already set: {current_active}")
            except Exception as e:
                logger.warning(f"Could not set active project (non-fatal): {e}")

        return True

    except Exception as e:
        # Fail hard: surface the error to the caller to block startup
        logger.error(f"Failed to initialize example project: {e}")
        raise RuntimeError(f"Failed to initialize example project: {e}") from e
