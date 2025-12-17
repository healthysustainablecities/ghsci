"""Helpers for initializing new project directories and configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import yaml

from ghsci.api.models import ProjectCreateRequest
from ghsci.settings.config import RasterConfig
from ghsci.utils.yaml_formatter import write_config_yaml

DATA_SUBDIRECTORIES: tuple[str, ...] = ("osm", "population", "pois", "regions")
TOP_LEVEL_DIRECTORIES: tuple[str, ...] = ("output",)

# Raster defaults matching RasterConfig model defaults
DEFAULT_RASTER_CONFIG = {
    "cell_size_m": RasterConfig.model_fields["cell_size_m"].default,
    "origin": RasterConfig.model_fields["origin"].default,
}


def generate_initial_config(request: ProjectCreateRequest) -> Dict[str, Any]:
    """Return the configuration dictionary for the new project from request.config."""

    # Config is always provided and contains the full configuration
    config = dict(request.config)

    if isinstance(config, dict):
        # Ensure network section exists
        if "network" not in config:
            config["network"] = {}

        # Ensure raster section exists with defaults
        raster = config.get("raster")
        if raster is None or (isinstance(raster, dict) and len(raster) == 0):
            config["raster"] = DEFAULT_RASTER_CONFIG.copy()
        elif isinstance(raster, dict):
            # Ensure defaults are present if missing
            raster.setdefault("cell_size_m", DEFAULT_RASTER_CONFIG["cell_size_m"])
            raster.setdefault("origin", DEFAULT_RASTER_CONFIG["origin"])

        # Ensure population section has required fields for service type
        population = config.get("population")
        if isinstance(population, dict) and population.get("type") == "service":
            if "service_url" not in population:
                population["service_url"] = "ghspop"
            if population.get("service_url") == "ghspop":
                if "year" not in population:
                    population["year"] = 2020
                if "resolution" not in population:
                    population["resolution"] = "3ss"

        # Ensure OSM section exists and has type
        osm = config.get("osm")
        if osm is None:
            config["osm"] = {"type": "service", "service_url": "overpass"}
        elif isinstance(osm, dict):
            if "type" not in osm:
                osm["type"] = "service"
            if osm.get("type") == "service" and "service_url" not in osm:
                osm["service_url"] = "overpass"
            elif osm.get("type") == "overpass":
                # Migrate old format
                osm["type"] = "service"
                osm["service_url"] = "overpass"

        # Ensure network section has required fields for service type
        network = config.get("network")
        if network is None or (isinstance(network, dict) and len(network) == 0):
            # Network is missing or empty dict - create full default config
            config["network"] = {
                "type": "service",
                "service_url": "osmnx",
                "network_type": "walk",
                "walk_speed_kmh": 5.0,
                "max_travel_time_min": 15,
                "max_distance_m": 50,
            }
        elif isinstance(network, dict):
            # Network exists but may be missing type/service_url
            if "type" not in network:
                network["type"] = "service"
            if network.get("type") == "service" and "service_url" not in network:
                network["service_url"] = "osmnx"
            # If network has type but is missing required fields for service type, add defaults
            if network.get("type") == "service" and "network_type" not in network:
                network.setdefault("network_type", "walk")
                network.setdefault("walk_speed_kmh", 5.0)
                network.setdefault("max_travel_time_min", 15)
                network.setdefault("max_distance_m", 50)

        # Ensure POIs section exists and has a schema-valid type.
        # Current supported types: "file" | "custom" (inline tags).
        pois = config.get("pois")
        if pois is None:
            # Default to the standard POIs CSV path used by the example project.
            config["pois"] = {
                "type": "file",
                "file": "data/pois/osm_destination_definitions.csv",
            }
        elif isinstance(pois, dict):
            if "type" not in pois:
                # Infer type from presence of a file field.
                pois["type"] = "file" if (pois.get("file") or "") else "custom"

            # Legacy: treat any prior "service" type as "custom".
            if pois.get("type") == "service":
                pois["type"] = "custom"

            # Drop legacy keys that are not part of the current schema.
            pois.pop("service_url", None)

    return config


def scaffold_project(project_dir: Path, request: ProjectCreateRequest) -> None:
    """Create the filesystem structure and config.yaml for a new project."""

    project_dir.mkdir(parents=True, exist_ok=True)

    data_dir = project_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    for subdir in DATA_SUBDIRECTORIES:
        (data_dir / subdir).mkdir(parents=True, exist_ok=True)

    for top_level in TOP_LEVEL_DIRECTORIES:
        (project_dir / top_level).mkdir(parents=True, exist_ok=True)

    config_path = project_dir / "config.yaml"
    if not config_path.exists():
        config_payload = generate_initial_config(request)
        write_config_yaml(config_path, config_payload, add_blank_lines=True)
