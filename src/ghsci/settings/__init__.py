from .state import get_settings, reload_settings, override_settings
settings = get_settings()
config = settings.user
core_config = settings.core