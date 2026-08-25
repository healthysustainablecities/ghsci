"""Postgres ``IndicatorCatalogRepository`` — the ``@indicator`` registry's sync.

Five tables, one atomic upsert, and a removal policy worth restating because it
looks like an omission: definitions whose slug is missing from the manifest are
LEFT IN PLACE. The sync runs at process start, and a transient missing slug must
not auto-deprecate an indicator that other rows already reference.

Definitions upsert on `slug`; inputs and dependencies are owned by their
definition and are cleared for the manifest's slugs then re-inserted. Cycle
detection runs in Python before any write, so a bad graph costs no rollback.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from ghsci.storage.errors import NotFoundError
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
    IndicatorDependencyRow,
    IndicatorInputRow,
)
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_DEF_COLUMNS = (
    "slug, name, description, category, version, status, computation_kind, "
    "implementation_ref, result_grain, applies_to, value_type, unit, valid_min, "
    "valid_max, aggregation_method, parameters_json, materializations_json, "
    "metadata_json, synced_at"
)
_INPUT_COLUMNS = (
    "indicator_slug, input_alias, input_kind, required, feature_type_slug, "
    "observation_attribute_key, feature_attribute_key, dependency_indicator_slug, "
    "asset_role, cardinality, filters_json, metadata_json"
)
_DEP_COLUMNS = "indicator_slug, depends_on_slug, dependency_role, weight, metadata_json"

# Everything the upsert overwrites — every definition column except the key.
_DEF_UPDATES = ", ".join(
    f"{c} = EXCLUDED.{c}" for c in _DEF_COLUMNS.split(", ") if c != "slug"
)


def _definition(d: dict[str, Any]) -> IndicatorDefinitionRow:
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
        applies_to=json_or(d["applies_to"], []),
        value_type=d["value_type"],
        unit=d["unit"],
        valid_min=d["valid_min"],
        valid_max=d["valid_max"],
        aggregation_method=d["aggregation_method"],
        parameters_json=json_or(d["parameters_json"], {}),
        materializations_json=json_or(d["materializations_json"], {}),
        metadata_json=json_or(d["metadata_json"], {}),
        synced_at=d["synced_at"],
    )


def _input(d: dict[str, Any]) -> IndicatorInputRow:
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
        filters_json=json_or(d["filters_json"], {}),
        metadata_json=json_or(d["metadata_json"], {}),
    )


def _dependency(d: dict[str, Any]) -> IndicatorDependencyRow:
    return IndicatorDependencyRow(
        indicator_slug=d["indicator_slug"],
        depends_on_slug=d["depends_on_slug"],
        dependency_role=d["dependency_role"],
        weight=d["weight"],
        metadata_json=json_or(d["metadata_json"], {}),
    )


class PostgresIndicatorCatalogRepository:
    def __init__(self, connections: PostgresConnections) -> None:
        # No lazy DDL in the constructor. The baseline creates its sync ledger
        # here; this schema declares it in the migration, where schema belongs.
        self._connections = connections

    def sync(self, manifest: CatalogManifest) -> None:
        from ghsci.storage.duckdb.indicator_catalog import _detect_cycle

        with self._connections.connection() as conn, conn.transaction():
            # The idempotency check is INSIDE the transaction that does the
            # write, and the ledger insert is ON CONFLICT DO NOTHING. The
            # baseline checks first and inserts last, which is sound only while
            # one writer is in the database: two workers starting together both
            # see no ledger row and both run the whole sync.
            if (
                conn.execute(
                    "SELECT 1 FROM indicator_catalog_sync WHERE manifest_hash = %s",
                    (manifest.manifest_hash,),
                ).fetchone()
                is not None
            ):
                return

            _detect_cycle(manifest.dependencies)
            now = datetime.now(UTC)
            slugs = [d.slug for d in manifest.definitions]

            self._upsert_definitions(conn, manifest.definitions, now)
            if slugs:
                # Inputs and dependencies are leaf tables — nothing references
                # them — so clear-and-reinsert keeps the registry the single
                # source of truth without orphaning anything.
                conn.execute(
                    "DELETE FROM indicator_dependency WHERE indicator_slug = ANY(%s)",
                    (slugs,),
                )
                conn.execute(
                    "DELETE FROM indicator_input WHERE indicator_slug = ANY(%s)",
                    (slugs,),
                )
            self._insert_inputs(conn, manifest.inputs)
            self._insert_dependencies(conn, manifest.dependencies)
            conn.execute(
                "INSERT INTO indicator_catalog_sync (manifest_hash, synced_at) "
                "VALUES (%s, %s) ON CONFLICT (manifest_hash) DO NOTHING",
                (manifest.manifest_hash, now),
            )

    def list_active(self) -> list[IndicatorDefinitionRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_DEF_COLUMNS} FROM indicator_definition "
                "WHERE status = 'active' ORDER BY slug"
            )
            return [_definition(r) for r in cur.fetchall()]

    def get(self, slug: str) -> IndicatorDefinitionRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_DEF_COLUMNS} FROM indicator_definition WHERE slug = %s",
                (slug,),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(slug)
        return _definition(row)

    def list_inputs(self, slug: str) -> list[IndicatorInputRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_INPUT_COLUMNS} FROM indicator_input "
                "WHERE indicator_slug = %s ORDER BY input_alias",
                (slug,),
            )
            return [_input(r) for r in cur.fetchall()]

    def list_dependencies(self, slug: str) -> list[IndicatorDependencyRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_DEP_COLUMNS} FROM indicator_dependency "
                "WHERE indicator_slug = %s ORDER BY depends_on_slug",
                (slug,),
            )
            return [_dependency(r) for r in cur.fetchall()]

    # -- internals ---------------------------------------------------

    def _upsert_definitions(
        self, conn: Any, definitions: list[IndicatorDefinitionRow], now: datetime
    ) -> None:
        """One statement for the whole manifest, where the baseline issues one
        per definition. `ON CONFLICT (slug) DO UPDATE` rather than delete-and-
        reinsert because `indicator_result_set.indicator_slug` references these
        rows — the baseline's reason is DuckDB refusing the DELETE, and the
        reference is just as real here."""
        if not definitions:
            return
        conn.cursor().executemany(
            f"INSERT INTO indicator_definition ({_DEF_COLUMNS}) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s, %s) "
            f"ON CONFLICT (slug) DO UPDATE SET {_DEF_UPDATES}",
            [
                (
                    d.slug,
                    d.name,
                    d.description,
                    d.category,
                    d.version,
                    d.status,
                    d.computation_kind,
                    d.implementation_ref,
                    d.result_grain,
                    Jsonb(d.applies_to),
                    d.value_type,
                    d.unit,
                    d.valid_min,
                    d.valid_max,
                    d.aggregation_method,
                    Jsonb(d.parameters_json or {}),
                    Jsonb(d.materializations_json or {}),
                    Jsonb(d.metadata_json or {}),
                    now,
                )
                for d in definitions
            ],
        )

    def _insert_inputs(self, conn: Any, inputs: list[IndicatorInputRow]) -> None:
        if not inputs:
            return
        conn.cursor().executemany(
            f"INSERT INTO indicator_input ({_INPUT_COLUMNS}) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [
                (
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
                    Jsonb(i.filters_json or {}),
                    Jsonb(i.metadata_json or {}),
                )
                for i in inputs
            ],
        )

    def _insert_dependencies(
        self, conn: Any, dependencies: list[IndicatorDependencyRow]
    ) -> None:
        if not dependencies:
            return
        conn.cursor().executemany(
            f"INSERT INTO indicator_dependency ({_DEP_COLUMNS}) "
            "VALUES (%s, %s, %s, %s, %s)",
            [
                (
                    d.indicator_slug,
                    d.depends_on_slug,
                    d.dependency_role,
                    d.weight,
                    Jsonb(d.metadata_json or {}),
                )
                for d in dependencies
            ],
        )


__all__ = ["PostgresIndicatorCatalogRepository"]
