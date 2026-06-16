"""In-memory ``IndicatorCatalogRepository``.

Per ``docs/architecture/09_INDICATOR_LIFECYCLE.md``: ``sync`` is
idempotent on ``manifest_hash``; the dependency graph is checked for
cycles via DFS-based topological sort and ``CycleDetectedError`` is
raised if any cycle is found. Partial failures are not possible in the
in-memory adapter because the upsert is dict-replacement.
"""

from __future__ import annotations

from collections import defaultdict

from ghsci.storage.errors import CycleDetectedError, NotFoundError
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
    IndicatorDependencyRow,
    IndicatorInputRow,
)


def _detect_cycle(deps: list[IndicatorDependencyRow]) -> None:
    graph: dict[str, list[str]] = defaultdict(list)
    for d in deps:
        graph[d.indicator_slug].append(d.depends_on_slug)

    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = defaultdict(int)

    def visit(node: str) -> None:
        color[node] = GRAY
        for nxt in graph.get(node, []):
            if color[nxt] == GRAY:
                raise CycleDetectedError(
                    "indicator dependency graph has a cycle",
                    context={"slug": node, "depends_on": nxt},
                )
            if color[nxt] == WHITE:
                visit(nxt)
        color[node] = BLACK

    for node in list(graph.keys()):
        if color[node] == WHITE:
            visit(node)


class InMemoryIndicatorCatalogRepository:
    def __init__(self) -> None:
        self._defs: dict[str, IndicatorDefinitionRow] = {}
        self._inputs: dict[str, list[IndicatorInputRow]] = {}
        self._deps: dict[str, list[IndicatorDependencyRow]] = {}
        self._last_manifest_hash: str | None = None

    def sync(self, manifest: CatalogManifest) -> None:
        if manifest.manifest_hash == self._last_manifest_hash:
            return
        _detect_cycle(manifest.dependencies)

        # Upsert each definition. Definitions whose slug is missing
        # from the new manifest are left in place — they may still be
        # referenced by indicator_result_set rows from prior runs and
        # silently dropping them would orphan those references. (Same
        # rationale as the DuckDB adapter; see that module.)
        for d in manifest.definitions:
            self._defs[d.slug] = d

        slugs_in_manifest = {d.slug for d in manifest.definitions}

        # Inputs/deps are owned by the definition: replace per slug.
        for slug in slugs_in_manifest:
            self._inputs.pop(slug, None)
            self._deps.pop(slug, None)
        for inp in manifest.inputs:
            self._inputs.setdefault(inp.indicator_slug, []).append(inp)
        for dep in manifest.dependencies:
            self._deps.setdefault(dep.indicator_slug, []).append(dep)

        self._last_manifest_hash = manifest.manifest_hash

    def list_active(self) -> list[IndicatorDefinitionRow]:
        return sorted(
            (d for d in self._defs.values() if d.status == "active"),
            key=lambda d: d.slug,
        )

    def get(self, slug: str) -> IndicatorDefinitionRow:
        try:
            return self._defs[slug]
        except KeyError as exc:
            raise NotFoundError(slug) from exc

    def list_inputs(self, slug: str) -> list[IndicatorInputRow]:
        return list(self._inputs.get(slug, []))

    def list_dependencies(self, slug: str) -> list[IndicatorDependencyRow]:
        return list(self._deps.get(slug, []))


__all__ = ["InMemoryIndicatorCatalogRepository"]
