from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterator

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
    get_settings.cache_clear()  # type: ignore[attr-defined]
    return get_settings()


@contextmanager
def override_settings(**overrides) -> Iterator[SettingsState]:
    """Temporarily override user settings within a context."""
    current = get_settings()
    new_user = current.user.model_copy(update=overrides)
    # Swap cache
    get_settings.cache_clear()  # type: ignore[attr-defined]
    try:
        # Monkey-patch by caching overridden instance
        @lru_cache(maxsize=1)
        def _patched_get_settings() -> SettingsState:
            return SettingsState(user=new_user, core=current.core)

        globals()["get_settings"] = _patched_get_settings
        yield _patched_get_settings()
    finally:
        # Restore
        globals()["get_settings"] = get_settings  # type: ignore[assignment]
        get_settings.cache_clear()  # type: ignore[attr-defined]
