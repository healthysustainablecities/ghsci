"""App catalog (Layer A2) — read-only registries shipped with each release.

Per ``docs/architecture/04_CONFIGURATION_MANAGEMENT.md``. The catalog is
the single source of truth for what users can select via
``ProjectConfig`` (loaders, presets, enums, etc.). Loaders + indicators
+ reports register themselves at import time in M5+; the dataset-preset
registry and the static enums ship now so M1's catalog API and
preset-resolution logic have something to read.
"""

from ghsci.catalog.enums import enums_payload
from ghsci.catalog.presets import DatasetPreset, UnknownPresetError, preset_registry
from ghsci.catalog.resolution import UnknownLoaderError, resolve_source_selection

__all__ = [
    "DatasetPreset",
    "UnknownLoaderError",
    "UnknownPresetError",
    "enums_payload",
    "preset_registry",
    "resolve_source_selection",
]
