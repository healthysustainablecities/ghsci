"""App catalog (Layer A2) — read-only registries shipped with each release.

Per ``docs/architecture/04_CONFIGURATION_MANAGEMENT.md``. The catalog is
the single source of truth for what users can select via
``ProjectConfig`` (loaders, presets, enums, etc.). Loaders + indicators
+ reports register themselves at import time in M5+; the dataset-preset
registry and the static enums ship now so M1's catalog API and
preset-resolution logic have something to read.
"""

from ghsci.catalog.enums import (
    COUNTRIES,
    CRS_CATALOG,
    LANGUAGES,
    QUALITY_FLAGS,
    RELATIONSHIP_KINDS,
    UPDATE_FREQUENCIES,
    VALUE_TYPES,
    EnumsPayload,
    enums_payload,
)
from ghsci.catalog.loaders import LoaderEntry, LoaderRegistry, loader_registry
from ghsci.catalog.presets import (
    DatasetPreset,
    PresetRegistry,
    UnknownPresetError,
    preset_registry,
)
from ghsci.catalog.resolution import (
    ResolvedSource,
    UnknownLoaderError,
    resolve_source_selection,
)

__all__ = [
    "COUNTRIES",
    "CRS_CATALOG",
    "DatasetPreset",
    "EnumsPayload",
    "LANGUAGES",
    "LoaderEntry",
    "LoaderRegistry",
    "PresetRegistry",
    "QUALITY_FLAGS",
    "RELATIONSHIP_KINDS",
    "ResolvedSource",
    "UPDATE_FREQUENCIES",
    "UnknownLoaderError",
    "UnknownPresetError",
    "VALUE_TYPES",
    "enums_payload",
    "loader_registry",
    "preset_registry",
    "resolve_source_selection",
]
