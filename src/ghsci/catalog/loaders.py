"""Source-loader catalog — a read-only view derived from the real
``@source_loader`` registry (single source of truth).

The catalog lists the **source-selectable** loaders: the ones a user picks
in a ``SourceSelection`` (population / OSM / GTFS), against which
``catalog.resolution`` validates a config's ``loader`` slug. It is derived
live from ``ghsci.loaders.registry.loader_registry`` (populated by the
``@source_loader`` decorators) rather than hand-maintained, so it can never
drift from the loaders that actually ship. The internal pipeline loaders
(network, sample_point, poi, open_space, accessibility) are never selected
as sources, so they are intentionally excluded.

Slug convention (matches the frontend + presets): ``{integration_role}_loader``
(e.g. ``raster_grid`` → ``raster_grid_loader``).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

CatalogRole = Literal[
    "population", "osm", "gtfs", "region", "reference_benchmark", "custom"
]
StorageType = Literal["raster", "vector", "tabular", "network", "gtfs"]


class LoaderEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    provider: str
    integration_role: CatalogRole
    storage_type: StorageType
    description: str | None = None


# The user-facing presentation for each source-selectable loader, keyed by the
# loader's technical ``integration_role``. This is display metadata only — the
# set of valid slugs comes from the registry, not from this map. A registered
# loader whose role is absent here is an internal pipeline stage, not a
# user-selectable source, and is omitted from the catalog.
_SOURCE_ROLES: dict[str, tuple[CatalogRole, StorageType, str]] = {
    "raster_grid": (
        "population",
        "raster",
        "Population (or any single-band raster) vectorised to grid cells.",
    ),
    "osm": ("osm", "vector", "OpenStreetMap PBF extract."),
    "gtfs": ("gtfs", "gtfs", "GTFS transit feed."),
}


def _slug(integration_role: str) -> str:
    return f"{integration_role}_loader"


class LoaderRegistry:
    """Read-only catalog of source-selectable loaders, derived live from the
    ``@source_loader`` registry. ``in``/``get``/``list`` reflect whatever the
    process has registered — no separate state to seed or keep in sync."""

    def _entries(self) -> dict[str, LoaderEntry]:
        # Import for the registration side-effect: the source-selectable +
        # foundational builtins register here (light geo deps only), so the
        # catalog is populated regardless of import order. Cached by Python's
        # import machinery, so this is cheap after the first call.
        import ghsci.loaders.builtins  # noqa: F401
        from ghsci.loaders.registry import loader_registry as runtime_registry

        out: dict[str, LoaderEntry] = {}
        for _cls, spec in runtime_registry.all_specs():
            meta = _SOURCE_ROLES.get(spec.integration_role)
            if meta is None:
                continue  # internal pipeline loader — not user-selectable
            catalog_role, storage_type, description = meta
            slug = _slug(spec.integration_role)
            out[slug] = LoaderEntry(
                slug=slug,
                provider=spec.provider,
                integration_role=catalog_role,
                storage_type=storage_type,
                description=description,
            )
        return out

    def get(self, slug: str) -> LoaderEntry | None:
        return self._entries().get(slug)

    def list(self) -> list[LoaderEntry]:
        return sorted(self._entries().values(), key=lambda e: e.slug)

    def __contains__(self, slug: object) -> bool:
        return isinstance(slug, str) and slug in self._entries()


loader_registry = LoaderRegistry()
"""Process-global catalog view. Derives from ``@source_loader`` registrations."""


__all__ = ["LoaderEntry", "LoaderRegistry", "loader_registry"]
