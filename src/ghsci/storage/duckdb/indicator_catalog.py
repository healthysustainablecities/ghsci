"""DuckDB-backed ``IndicatorCatalogRepository``.

Atomic upsert (per ``09_INDICATOR_LIFECYCLE.md``): the sync writes
through ``ghsci.storage.duckdb.transactions.atomic()``. Definitions
land via ``INSERT ... ON CONFLICT (slug) DO UPDATE`` so a re-sync
after any ``indicator_result_set`` rows have been written succeeds
(DuckDB v1.x rejects DELETE on parents referenced by child FKs;
ON CONFLICT DO UPDATE is exempted from that restriction).

Inputs and dependencies are owned by the definition: the sync clears
them for the slugs in the manifest then re-inserts (these tables are
leaf nodes — no child FKs reference them).

**Removal policy**: definitions whose slug is missing from the
manifest are left in place. Marking-as-deprecated is a v1.x
enhancement (would require a separate "deprecate-by-slug" admin
operation; not on the sync path because the sync runs at process
start and a transient missing slug shouldn't auto-deprecate).

Idempotency on ``manifest_hash`` is tracked in
``catalog.indicator_catalog_sync`` (created lazily by the adapter).
Cycle detection runs in Python before any write touches the DB.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

import duckdb

from ghsci.storage.duckdb._shared import aware as _aware
from ghsci.storage.duckdb._shared import (
    coerce_json,
    fetch_all_dicts,
    fetch_one_dict,
    placeholders,
)
from ghsci.storage.duckdb.transactions import atomic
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


_DEF_COLUMNS = (
    "slug, name, description, category, version, status, "
    "computation_kind, implementation_ref, result_grain, applies_to, "
    "value_type, unit, valid_min, valid_max, aggregation_method, "
    "parameters_json, materializations_json, metadata_json, synced_at"
)
_INPUT_COLUMNS = (
    "indicator_slug, input_alias, input_kind, required, "
    "feature_type_slug, observation_attribute_key, feature_attribute_key, "
    "dependency_indicator_slug, asset_role, cardinality, "
    "filters_json, metadata_json"
)
_DEP_COLUMNS = "indicator_slug, depends_on_slug, dependency_role, weight, metadata_json"


def _def_from_dict(d: dict[str, Any]) -> IndicatorDefinitionRow:
    return IndicatorDefinitionRow(
        slug=d["slug"],
        name=d["name"],
        description=d["description"],
        category=d["category"],
        version=d["version"],
        status=d["status"],
        computation_kind=d["computation_kind"],
        implementation_ref=d["implementation_ref"],
        result_grain=d["result_grain"],
        applies_to=coerce_json(d["applies_to"]) or [],
        value_type=d["value_type"],
        unit=d["unit"],
        valid_min=d["valid_min"],
        valid_max=d["valid_max"],
        aggregation_method=d["aggregation_method"],
        parameters_json=coerce_json(d["parameters_json"]) or {},
        materializations_json=coerce_json(d["materializations_json"]) or {},
        metadata_json=coerce_json(d["metadata_json"]) or {},
        synced_at=_aware(d["synced_at"]),
    )


def _input_from_dict(d: dict[str, Any]) -> IndicatorInputRow:
    return IndicatorInputRow(
        indicator_slug=d["indicator_slug"],
        input_alias=d["input_alias"],
        input_kind=d["input_kind"],
        required=d["required"],
        feature_type_slug=d["feature_type_slug"],
        observation_attribute_key=d["observation_attribute_key"],
        feature_attribute_key=d["feature_attribute_key"],
        dependency_indicator_slug=d["dependency_indicator_slug"],
        asset_role=d["asset_role"],
        cardinality=d["cardinality"],
        filters_json=coerce_json(d["filters_json"]) or {},
        metadata_json=coerce_json(d["metadata_json"]) or {},
    )


def _dep_from_dict(d: dict[str, Any]) -> IndicatorDependencyRow:
    return IndicatorDependencyRow(
        indicator_slug=d["indicator_slug"],
        depends_on_slug=d["depends_on_slug"],
        dependency_role=d["dependency_role"],
        weight=d["weight"],
        metadata_json=coerce_json(d["metadata_json"]) or {},
    )


_SYNC_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS catalog.indicator_catalog_sync (
    manifest_hash  TEXT PRIMARY KEY,
    synced_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


class DuckdbIndicatorCatalogRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection
        self._con.execute(_SYNC_TABLE_DDL)

    def sync(self, manifest: CatalogManifest) -> None:
        existing = self._con.execute(
            "SELECT 1 FROM catalog.indicator_catalog_sync WHERE manifest_hash = ?",
            [manifest.manifest_hash],
        ).fetchone()
        if existing is not None:
            return

        _detect_cycle(manifest.dependencies)

        with atomic(self._con):
            now = datetime.now(UTC)
            slugs_in_manifest = [d.slug for d in manifest.definitions]

            # Upsert each definition. ON CONFLICT DO UPDATE on the
            # primary key (slug) is allowed even when child FKs (e.g.
            # indicator_result_set.indicator_slug) reference this row;
            # see module docstring for the DuckDB v1.x rationale.
            for d in manifest.definitions:
                self._con.execute(
                    f"INSERT INTO curated.indicator_definition ({_DEF_COLUMNS}) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (slug) DO UPDATE SET "
                    "name = excluded.name, "
                    "description = excluded.description, "
                    "category = excluded.category, "
                    "version = excluded.version, "
                    "status = excluded.status, "
                    "computation_kind = excluded.computation_kind, "
                    "implementation_ref = excluded.implementation_ref, "
                    "result_grain = excluded.result_grain, "
                    "applies_to = excluded.applies_to, "
                    "value_type = excluded.value_type, "
                    "unit = excluded.unit, "
                    "valid_min = excluded.valid_min, "
                    "valid_max = excluded.valid_max, "
                    "aggregation_method = excluded.aggregation_method, "
                    "parameters_json = excluded.parameters_json, "
                    "materializations_json = excluded.materializations_json, "
                    "metadata_json = excluded.metadata_json, "
                    "synced_at = excluded.synced_at",
                    [
                        d.slug,
                        d.name,
                        d.description,
                        d.category,
                        d.version,
                        d.status,
                        d.computation_kind,
                        d.implementation_ref,
                        d.result_grain,
                        json.dumps(d.applies_to),
                        d.value_type,
                        d.unit,
                        d.valid_min,
                        d.valid_max,
                        d.aggregation_method,
                        json.dumps(d.parameters_json or {}),
                        json.dumps(d.materializations_json or {}),
                        json.dumps(d.metadata_json or {}),
                        now,
                    ],
                )

            # Inputs and dependencies are leaf tables (no child FKs
            # point at them) — clear and re-insert is safe and keeps
            # the repository's-source-of-truth contract clean.
            if slugs_in_manifest:
                ph = placeholders(len(slugs_in_manifest))
                self._con.execute(
                    f"DELETE FROM curated.indicator_dependency "
                    f"WHERE indicator_slug IN ({ph})",
                    slugs_in_manifest,
                )
                self._con.execute(
                    f"DELETE FROM curated.indicator_input "
                    f"WHERE indicator_slug IN ({ph})",
                    slugs_in_manifest,
                )

            for i in manifest.inputs:
                self._con.execute(
                    f"INSERT INTO curated.indicator_input ({_INPUT_COLUMNS}) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        i.indicator_slug,
                        i.input_alias,
                        i.input_kind,
                        i.required,
                        i.feature_type_slug,
                        i.observation_attribute_key,
                        i.feature_attribute_key,
                        i.dependency_indicator_slug,
                        i.asset_role,
                        i.cardinality,
                        json.dumps(i.filters_json or {}),
                        json.dumps(i.metadata_json or {}),
                    ],
                )
            for dep in manifest.dependencies:
                self._con.execute(
                    f"INSERT INTO curated.indicator_dependency ({_DEP_COLUMNS}) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [
                        dep.indicator_slug,
                        dep.depends_on_slug,
                        dep.dependency_role,
                        dep.weight,
                        json.dumps(dep.metadata_json or {}),
                    ],
                )

            self._con.execute(
                "INSERT INTO catalog.indicator_catalog_sync "
                "(manifest_hash, synced_at) VALUES (?, ?)",
                [manifest.manifest_hash, now],
            )

    def list_active(self) -> list[IndicatorDefinitionRow]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_DEF_COLUMNS} FROM curated.indicator_definition "
                "WHERE status = 'active' ORDER BY slug"
            )
        )
        return [_def_from_dict(r) for r in rows]

    def get(self, slug: str) -> IndicatorDefinitionRow:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_DEF_COLUMNS} FROM curated.indicator_definition "
                "WHERE slug = ?",
                [slug],
            )
        )
        if row is None:
            raise NotFoundError(slug)
        return _def_from_dict(row)

    def list_inputs(self, slug: str) -> list[IndicatorInputRow]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_INPUT_COLUMNS} FROM curated.indicator_input "
                "WHERE indicator_slug = ? ORDER BY input_alias",
                [slug],
            )
        )
        return [_input_from_dict(r) for r in rows]

    def list_dependencies(self, slug: str) -> list[IndicatorDependencyRow]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_DEP_COLUMNS} FROM curated.indicator_dependency "
                "WHERE indicator_slug = ? ORDER BY depends_on_slug",
                [slug],
            )
        )
        return [_dep_from_dict(r) for r in rows]


__all__ = ["DuckdbIndicatorCatalogRepository"]
