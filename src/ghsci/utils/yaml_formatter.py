"""YAML formatting utilities for configuration files."""

from typing import Any, Dict


def format_config_yaml(config_data: Dict[str, Any]) -> str:
    """
    Format YAML configuration with section comments and proper spacing.

    Args:
        config_data: Dictionary containing configuration data

    Returns:
        Formatted YAML string with comments and spacing
    """
    # Define section order and comments
    section_comments = {
        "region": "# Geographic region configuration",
        "osm": "# OpenStreetMap data configuration",
        "pois": "# Points of Interest configuration",
        "population": "# Population data configuration",
        "network": "# Network analysis configuration",
        "raster": "# Raster processing configuration",
    }

    # Order sections consistently
    ordered_sections = ["region", "osm", "pois", "population", "network", "raster"]

    # Build formatted YAML
    lines = []
    for section in ordered_sections:
        if section in config_data:
            # Add comment and empty line before section (except first)
            if lines:
                lines.append("")
            if section in section_comments:
                lines.append(section_comments[section])

            # Add section with proper indentation
            section_data = config_data[section]
            if isinstance(section_data, dict):
                lines.append(f"{section}:")
                for key, value in section_data.items():
                    if isinstance(value, str) and "\n" in value:
                        # Handle multiline strings
                        lines.append(f"  {key}: |")
                        for line in value.split("\n"):
                            lines.append(f"    {line}")
                    else:
                        lines.append(f"  {key}: {value}")
            else:
                lines.append(f"{section}: {section_data}")

    # Add any remaining sections not in our ordered list
    for key, value in config_data.items():
        if key not in ordered_sections:
            if lines:
                lines.append("")
            lines.append(f"{key}: {value}")

    return "\n".join(lines)
