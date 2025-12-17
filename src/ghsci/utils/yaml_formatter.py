"""YAML formatting utilities for configuration files using ruamel.yaml."""

from pathlib import Path
from typing import Any, Dict

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap


def create_yaml_formatter() -> YAML:
    """Create a configured YAML formatter with proper formatting settings.

    Returns:
        Configured YAML instance with consistent formatting options
    """
    yaml_formatter = YAML()
    yaml_formatter.preserve_quotes = True
    yaml_formatter.width = 1000  # Prevent unwanted line wrapping
    yaml_formatter.indent(mapping=2, sequence=4, offset=2)
    yaml_formatter.default_flow_style = False
    yaml_formatter.allow_unicode = True
    return yaml_formatter


def format_config_yaml(
    config_data: Dict[str, Any],
    add_blank_lines: bool = True,
    section_order: list[str] | None = None,
    section_comments: Dict[str, str] | None = None,
) -> str:
    """Format YAML configuration with proper spacing and structure.

    Uses ruamel.yaml for reliable formatting with optional blank lines between
    top-level sections for better readability. Can preserve section ordering
    and add section comments if provided.

    Args:
        config_data: Dictionary containing configuration data
        add_blank_lines: If True, add blank lines between top-level sections
        section_order: Optional list of keys in desired order (if None, preserves dict order)
        section_comments: Optional dict mapping section keys to comment strings

    Returns:
        Formatted YAML string
    """
    yaml_formatter = create_yaml_formatter()

    # If section_order is provided, reorder the dict
    if section_order:
        ordered_data = CommentedMap()
        # Add sections in specified order
        for key in section_order:
            if key in config_data:
                ordered_data[key] = config_data[key]
        # Add any remaining keys not in the order list
        for key, value in config_data.items():
            if key not in section_order:
                ordered_data[key] = value
        cm = ordered_data
    else:
        cm = CommentedMap(config_data)

    # Add comments if provided
    if section_comments:
        for key, comment in section_comments.items():
            if key in cm:
                cm.yaml_set_comment_before_after_key(key, before=comment)

    # Add blank lines between sections
    if add_blank_lines:
        keys = list(cm.keys())
        for i, key in enumerate(keys[1:], start=1):  # Skip first key
            # Get existing comment if any
            existing_comment = cm.ca.items.get(key, [None, None, None, None])
            before_comment = existing_comment[0] if existing_comment[0] else []
            # Add blank line before comment or key
            if before_comment:
                # Insert blank line before existing comment
                cm.yaml_set_comment_before_after_key(
                    key, before=["\n"] + before_comment
                )
            else:
                # Add blank line before key
                cm.yaml_set_comment_before_after_key(key, before="\n")

    # Dump to string
    from io import StringIO

    stream = StringIO()
    yaml_formatter.dump(cm, stream)
    return stream.getvalue()


def write_config_yaml(
    config_path: Path, config_data: Dict[str, Any], add_blank_lines: bool = True
) -> None:
    """Write configuration data to a YAML file with proper formatting.

    Args:
        config_path: Path to the YAML file to write
        config_data: Dictionary containing configuration data
        add_blank_lines: If True, add blank lines between top-level sections
    """
    formatted_yaml = format_config_yaml(config_data, add_blank_lines=add_blank_lines)
    config_path.write_text(formatted_yaml)
