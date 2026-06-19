"""Registry-backed ``DatasetPresetRepository`` shared by both storage backends.

Per ``docs/architecture/04_CONFIGURATION_MANAGEMENT.md`` Layer A: the in-process
``ghsci.catalog.preset_registry`` is the source of truth in v1; the per-project
``catalog.dataset_preset`` table is a future-PostgreSQL projection. Both the DuckDB
and (until it is removed) in-memory backends therefore read the same registry in v1,
so this implementation lives in a backend-neutral module rather than under
``storage.memory`` — the DuckDB backend must not depend on the in-memory package
(Dependency Rule; see ``docs/adr/0001-eliminate-in-memory-storage-adapter.md``).
"""

from __future__ import annotations

from ghsci.catalog import preset_registry
from ghsci.storage.errors import NotFoundError
from ghsci.storage.interfaces.dataset_preset import DatasetPresetRow


def _to_row(preset: object) -> DatasetPresetRow:
    """Translate ``ghsci.catalog.DatasetPreset`` → ``DatasetPresetRow``."""
    # ``preset`` is a ghsci.catalog.DatasetPreset — typed at runtime,
    # but the storage layer's port returns the row type.
    return DatasetPresetRow(
        id=preset.id,  # type: ignore[attr-defined]
        loader=preset.loader,  # type: ignore[attr-defined]
        default_params_json=dict(preset.default_params),  # type: ignore[attr-defined]
        metadata_json=preset.metadata.model_dump(mode="json"),  # type: ignore[attr-defined]
    )


class InMemoryDatasetPresetRepository:
    """``DatasetPresetRepository`` reading the in-process Layer-A preset registry."""

    def get(self, preset_id: str) -> DatasetPresetRow:
        try:
            return _to_row(preset_registry.get(preset_id))
        except LookupError as exc:
            raise NotFoundError(f"dataset_preset {preset_id!r} not registered") from exc

    def list(self, *, loader: str | None = None) -> list[DatasetPresetRow]:
        return [_to_row(p) for p in preset_registry.list(loader=loader)]


__all__ = ["InMemoryDatasetPresetRepository"]
