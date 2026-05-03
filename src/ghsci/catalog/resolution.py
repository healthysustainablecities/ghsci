"""``SourceSelection`` resolution.

Applied at save time and again at apply time, so both saved intent and
the snapshot agree (per ``04_CONFIGURATION_MANAGEMENT.md`` "Resolution
rule"). The resolved value is what flows into ``catalog.data_source``
rows and is frozen into the snapshot's ``config_json``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.catalog.loaders import loader_registry as default_loader_registry
from ghsci.catalog.presets import preset_registry as default_preset_registry
from ghsci.settings.metadata import DatasetMetadata
from ghsci.settings.sources import SourceSelection


class UnknownLoaderError(LookupError):
    code = "unknown_loader"


class ResolvedSource(BaseModel):
    """Frozen, fully-resolved source. Reports read its ``metadata`` directly."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    loader: str
    preset: str | None
    params: dict[str, Any]
    metadata: DatasetMetadata


def _merge_metadata(
    base: DatasetMetadata, override: DatasetMetadata | None
) -> DatasetMetadata:
    if override is None:
        return base
    base_dict = base.model_dump()
    for key, value in override.model_dump(exclude_unset=True).items():
        base_dict[key] = value
    return DatasetMetadata.model_validate(base_dict)


def resolve_source_selection(
    selection: SourceSelection,
    *,
    presets: Any = None,
    loaders: Any = None,
) -> ResolvedSource:
    """Resolve a ``SourceSelection`` into a ``ResolvedSource``.

    Validates ``loader`` against the loader registry; if ``preset`` is
    set, validates against the preset registry and merges
    ``default_params`` + ``metadata`` (user fields win).
    """

    presets = presets if presets is not None else default_preset_registry
    loaders = loaders if loaders is not None else default_loader_registry

    if selection.loader not in loaders:
        raise UnknownLoaderError(selection.loader)

    if selection.preset is None:
        # SourceSelection's own validator already enforced metadata
        # completeness for custom uploads, so .metadata is non-None here.
        assert selection.metadata is not None
        return ResolvedSource(
            loader=selection.loader,
            preset=None,
            params=dict(selection.params),
            metadata=selection.metadata,
        )

    bundled = presets.get(selection.preset)
    if bundled.loader != selection.loader:
        raise ValueError(
            f"preset {selection.preset!r} targets loader "
            f"{bundled.loader!r}, not {selection.loader!r}"
        )

    merged_params = {**bundled.default_params, **selection.params}
    merged_metadata = _merge_metadata(bundled.metadata, selection.metadata)
    return ResolvedSource(
        loader=selection.loader,
        preset=selection.preset,
        params=merged_params,
        metadata=merged_metadata,
    )
