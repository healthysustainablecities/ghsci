from typing import TYPE_CHECKING

from .state import get_settings, reload_settings


# Use PEP 562 module __getattr__ for dynamic settings access
def __getattr__(name: str):
    """Dynamically resolve settings attributes to always get fresh values after reload.

    This ensures that when reload_settings() is called, all subsequent accesses
    to settings, config, and core_config get the updated values.

    Supported attributes:
    - settings: Full SettingsState object
    - config: UserConfig (settings.user)
    - core_config: CoreConfig (settings.core)
    """
    if name == "settings":
        return get_settings()
    elif name == "config":
        return get_settings().user
    elif name == "core_config":
        return get_settings().core
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


# For type checking and IDE support
if TYPE_CHECKING:
    from .config import UserConfig
    from .core_config import CoreConfig
    from .state import SettingsState

    settings: SettingsState
    config: UserConfig
    core_config: CoreConfig
