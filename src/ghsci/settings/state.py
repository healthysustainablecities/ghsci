from dataclasses import dataclass
from functools import lru_cache

from .config import UserConfig
from .core_config import CoreConfig
from .loader import load_user_config


@dataclass(frozen=True)
class SettingsState:
    user: UserConfig
    core: CoreConfig


@lru_cache(maxsize=1)
def get_settings() -> SettingsState:
    # Import inside to avoid circular import at module load time
    user = load_user_config()
    # Create a fresh CoreConfig instance to ensure it reflects current project state
    core = CoreConfig()
    return SettingsState(user=user, core=core)


def reload_settings() -> SettingsState:
    """Reload settings and clear all caches."""
    get_settings.cache_clear()  # type: ignore[attr-defined]
    # Also clear project name cache to force re-resolution
    from .loader import _project_name_cache

    _project_name_cache.clear()
    return get_settings()
