"""Source-loader catalog — a read-only view derived from the real
``@source_loader`` definitions (single source of truth).

The catalog lists the **source-selectable** loaders: the ones a user picks
in a ``SourceSelection`` (population / OSM / GTFS), against which
``catalog.resolution`` validates a config's ``loader`` slug. It is derived
from those loaders' ``@source_loader`` specs rather than hand-maintained, so
it can never drift from the loaders that actually ship. The internal pipeline
loaders (network, sample_point, poi, open_space, accessibility) are never
selected as sources, so they are intentionally excluded.

The spec is read off the loader **class** (stamped at decoration time), not
the process-global ``loader_registry`` — so the catalog stays stable even
while a test fixture temporarily clears/replaces that registry to install
stub loaders; a user's config still names the real loaders, so resolution
must keep validating against them.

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
        # The source-selectable loaders, read from their @source_loader specs on
        # the classes (not the mutable global registry — see module docstring).
        # These modules import only light geo deps at module level, so this is
        # cheap. Adding a user-selectable source = add its class here.
        from ghsci.loaders.builtins import GtfsLoader, OsmLoader, RasterGridLoader
        from ghsci.loaders.decorator import LoaderSpec

        out: dict[str, LoaderEntry] = {}
        source_loaders: tuple[type, ...] = (RasterGridLoader, OsmLoader, GtfsLoader)
        for cls in source_loaders:
            spec: LoaderSpec = cls.__loader_spec__  # type: ignore[attr-defined]
            catalog_role, storage_type, description = _SOURCE_ROLES[
                spec.integration_role
            ]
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
