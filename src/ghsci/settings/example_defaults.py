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
        print(f"ℹ️ example data: copied OSM -> {osm_dest}")
        summary["copied"].append(str(osm_dest))
    else:
        print(f"ℹ️ example data: OSM present -> {osm_dest}")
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
        print(f"ℹ️ example data: copied population -> {pop_dest}")
        summary["copied"].append(str(pop_dest))
    else:
        print(f"ℹ️ example data: population present -> {pop_dest}")
        summary["existing"].append(str(pop_dest))

    # Region boundary
    region_filename = "example_las_palmas_region.geojson"
    region_source = data_dir_root / "regions" / region_filename
    region_dest = data_dir / "regions" / region_filename
    if region_source.exists() and not region_dest.exists():
        shutil.copy2(region_source, region_dest)
        print(f"ℹ️ example data: copied region -> {region_dest}")
        summary["copied"].append(str(region_dest))
    else:
        print(f"ℹ️ example data: region present -> {region_dest}")
        summary["existing"].append(str(region_dest))

    # POI definitions (fallback to embedded CSV if source missing)
    pois_filename = "osm_destination_definitions.csv"
    pois_source = data_dir_root / "pois" / pois_filename
    pois_dest = data_dir / "pois" / pois_filename
    if pois_source.exists() and not pois_dest.exists():
        shutil.copy2(pois_source, pois_dest)
        print(f"ℹ️ example data: copied POIs -> {pois_dest}")
        summary["copied"].append(str(pois_dest))
    elif not pois_dest.exists():
        pois_dest.write_text(get_example_pois_csv_content())
        print(f"ℹ️ example data: wrote fallback POIs -> {pois_dest}")
        summary["copied"].append(str(pois_dest))
    else:
        print(f"ℹ️ example data: POIs present -> {pois_dest}")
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

        import yaml

        if not config_path.exists():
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

        # Ensure a corresponding DB row exists (idempotent, MUST succeed)
        from ghsci.spatial.storage.connection_manager import (
            configure_connection,
            execute_write,
        )

        from .core_config import CoreConfig
        from .loader import (
            get_active_project,
            get_project_id_by_name,
            set_active_project,
        )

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
        # Set active project only if no active project is currently configured
        try:
            current_active = get_active_project()
        except Exception:
            current_active = None
        if not current_active:
            set_active_project(example_id)

        return True

    except Exception as e:
        # Fail hard: surface the error to the caller to block startup
        raise RuntimeError(f"Failed to initialize example project: {e}") from e
