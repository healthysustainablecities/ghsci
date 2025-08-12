from dataclasses import dataclass
from functools import lru_cache
from contextlib import contextmanager
from typing import Iterator

from .loader import load_user_config
from .core_config import CoreConfig


@dataclass(frozen=True)
class SettingsState:
    user: object  # forward ref to avoid import cycle at import time
    core: CoreConfig


@lru_cache(maxsize=1)
def get_settings() -> SettingsState:
    # Import inside to avoid circular import at module load time
    user = load_user_config()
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

        globals()['get_settings'] = _patched_get_settings
        yield _patched_get_settings()
    finally:
        # Restore
        globals()['get_settings'] = get_settings  # type: ignore[assignment]
        get_settings.cache_clear()  # type: ignore[attr-defined]

