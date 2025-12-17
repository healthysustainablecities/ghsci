"""GHSCI API package."""

# Avoid circular imports by not accessing settings at module level
__version__ = "1.0.0"  # Default version, will be overridden at runtime if needed


def get_api_version() -> str:
    """Get API version from settings (lazy evaluation to avoid circular imports)."""
    import ghsci.settings as settings_mod

    return settings_mod.get_settings().core.api_version
