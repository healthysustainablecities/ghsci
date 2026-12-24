"""Process-global loader registry.

Single source of truth for "which loaders does this Python process
know about?". Concrete loaders are registered at import time via the
``@source_loader`` decorator; the loader DAG runner and the
``catalog.data_source`` sync read from this registry.
"""

from __future__ import annotations

from ghsci.loaders.decorator import LoaderSpec


class LoaderRegistryError(LookupError):
    """Lookup failure or duplicate registration in the loader registry."""

    code = "loader_registry"


class LoaderRegistry:
    """Indexed by ``(provider, integration_role)``.

    Process-global by convention (the module-level ``loader_registry``
    instance is what ``@source_loader`` writes to), but the class is
    plain so tests can construct an isolated registry and register
    test-only loaders without polluting global state.
    """

    def __init__(self) -> None:
        self._loaders: dict[tuple[str, str], type] = {}

    def register(self, cls: type) -> None:
        spec = getattr(cls, "__loader_spec__", None)
        if not isinstance(spec, LoaderSpec):
            raise LoaderRegistryError(
                f"{cls.__name__} has no __loader_spec__ attribute; "
                "use @source_loader to register",
            )
        key = (spec.provider, spec.integration_role)
        if key in self._loaders and self._loaders[key] is not cls:
            raise LoaderRegistryError(
                f"loader already registered for (provider={spec.provider!r}, "
                f"integration_role={spec.integration_role!r})",
            )
        self._loaders[key] = cls

    def by_integration_role(self, integration_role: str) -> list[type]:
        """All registered loaders that fill the given role (e.g. all
        ``population_raster`` providers)."""
        return [
            cls for (_, role), cls in self._loaders.items() if role == integration_role
        ]

    def all_specs(self) -> list[tuple[type, LoaderSpec]]:
        """Snapshot of every registered loader and its spec, in
        registration order."""
        return [
            (cls, cls.__loader_spec__)  # type: ignore[attr-defined]
            for cls in self._loaders.values()
        ]


# Process-global registry. ``@source_loader`` writes to this; the
# loader DAG runner reads from it.
loader_registry: LoaderRegistry = LoaderRegistry()


__all__ = ["LoaderRegistry", "LoaderRegistryError", "loader_registry"]
