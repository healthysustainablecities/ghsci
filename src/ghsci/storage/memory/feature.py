"""In-memory ``FeatureRepository`` with current-row uniqueness RMW.

Per ``docs/architecture/06_CANONICAL_DATA_MODEL.md`` ``curated.feature``:
at most one row with ``is_current = true`` per
``(feature_type_id, source_id, source_record_ref)``. The repository
enforces this at the application layer via read-modify-write
(retire-old + insert-new in one logical transaction).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import FeatureId, ScenarioId
from ghsci.storage.interfaces.feature import (
    FeatureCountRow,
    FeatureGeoJSONRow,
    FeatureRow,
    FeatureWrite,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.scenario_overlay import (
    apply_feature_get_overlay,
    apply_feature_overlay,
)


class InMemoryFeatureRepository:
    def __init__(self, scenarios: ScenarioRepository | None = None) -> None:
        self._rows: dict[FeatureId, FeatureRow] = {}
        self._scenarios: ScenarioRepository | None = scenarios

    def _bind_scenarios(self, scenarios: ScenarioRepository) -> None:
        """Late-bind the scenario repository (resolves the bootstrap
        cycle in MemoryProjectBackend's constructor)."""
        self._scenarios = scenarios

    def _identity(self, write: FeatureWrite) -> tuple[Any, Any, str]:
        return (write.feature_type_id, write.source_id, write.source_record_ref)

    def existing_ids(self, ids: Iterable[FeatureId]) -> set[FeatureId]:
        """Return the subset of ``ids`` present in ``curated.feature``.

        Public existence probe used by the observation / indicator_result /
        feature_relationship adapters for app-layer FK validation, so they
        don't reach into this repository's private row map.
        """
        return {fid for fid in ids if fid in self._rows}

    def current_ids(self, ids: Iterable[FeatureId]) -> set[FeatureId]:
        """Return the subset of ``ids`` whose feature rows are current."""
        return {
            fid
            for fid in ids
            if (row := self._rows.get(fid)) is not None and row.is_current
        }

    def bulk_insert_features(
        self, features: Iterable[FeatureWrite]
    ) -> list[FeatureRow]:
        writes = list(features)
        # Caller-provided ids must be unique within a batch (parity
        # with the DuckDB adapter, where DuckDB's PK constraint
        # would reject mid-batch — the front-loaded check turns that
        # into a clean PreconditionFailedError).
        provided = [w.id for w in writes if w.id is not None]
        if provided and len(set(provided)) != len(provided):
            from collections import Counter

            from ghsci.storage.errors import PreconditionFailedError

            dups = [k for k, v in Counter(provided).items() if v > 1]
            raise PreconditionFailedError(
                f"FeatureWrite batch has duplicate caller-provided ids: "
                f"{[str(d) for d in dups]!r}",
            )

        inserted: list[FeatureRow] = []
        now = datetime.now(UTC)

        for write in writes:
            identity = self._identity(write)

            # Codex M6 review #28: if an existing current row matches
            # this write's content (geometry/attrs/type/name), no-op
            # — preserve its feature_id so re-applies of unchanged
            # content stay stable for scenario consumers.
            #
            # The "at most one current row per identity" invariant
            # is enforced by the retire loop below, NOT by an
            # early ``break`` here — using ``break`` to short-
            # circuit could mask an invariant violation if two
            # current rows ever existed for the same identity.
            # (M7 review round 4 #2.) Iterate to completion; the
            # first content match wins.
            new_attrs = dict(write.attributes_json or {})
            existing_match: FeatureRow | None = None
            for row in self._rows.values():
                if not row.is_current:
                    continue
                if (
                    row.feature_type_id,
                    row.source_id,
                    row.source_record_ref,
                ) != identity:
                    continue
                if (
                    row.type_slug == write.type_slug
                    and row.name == write.name
                    and row.attributes_json == new_attrs
                    and row.geometry_wkb_hex.upper() == write.geometry_wkb_hex.upper()
                ):
                    existing_match = row
                    break
            if existing_match is not None:
                inserted.append(existing_match)
                continue

            # Retire any existing current row with the same identity.
            had_existing = False
            for row_id, row in list(self._rows.items()):
                if (
                    row.is_current
                    and (row.feature_type_id, row.source_id, row.source_record_ref)
                    == identity
                ):
                    self._rows[row_id] = row.model_copy(
                        update={"valid_to": now, "is_current": False}
                    )
                    had_existing = True

            # First-insert path: honor caller's deterministic id.
            # Retire-then-insert path: fresh uuid4 to avoid colliding
            # with the just-retired row OR any historical retired
            # row in the dict. Parity with DuckDB adapter (which
            # would raise a PK constraint here).
            if had_existing:
                new_id_raw = FeatureId(uuid4())
            else:
                new_id_raw = write.id if write.id is not None else FeatureId(uuid4())

            new_row = FeatureRow(
                id=new_id_raw,
                feature_type_id=write.feature_type_id,
                type_slug=write.type_slug,
                source_id=write.source_id,
                ingestion_run_id=write.ingestion_run_id,
                geometry_wkb_hex=write.geometry_wkb_hex,
                name=write.name,
                source_record_ref=write.source_record_ref,
                attributes_json=dict(write.attributes_json or {}),
                valid_from=write.valid_from,
                valid_to=None,
                is_current=True,
                created_at=now,
            )
            self._rows[new_row.id] = new_row
            inserted.append(new_row)

        # Orphan retirement (parity with the DuckDB adapter), keyed on the
        # ingestion run. The incoming batch's ingestion run is authoritative
        # for each (feature_type_id, source_id) group: retire a current row in
        # that group only when it is BOTH absent from this batch's refs AND
        # from a DIFFERENT ingestion run. That retires the orphans of a CHANGED
        # re-apply (new ingestion_run_id → e.g. RasterGridLoader after the AOI
        # changes emits new px_{row}_{col} ids), without falsely retiring:
        #   * siblings written in the SAME run (a chunked/multi-batch write, or
        #     two features authored by one ingestion) — the run guard keeps
        #     them; this is why a one-element incremental batch no longer nukes
        #     its same-source siblings (the old ref-only sweep did);
        #   * branch-1 UNCHANGED features across a content-changed re-apply —
        #     they keep their old run_id but their ref reappears in the batch,
        #     so the ref guard keeps them.
        from collections import defaultdict

        keep_refs: dict[tuple[Any, Any], set[str]] = defaultdict(set)
        keep_runs: dict[tuple[Any, Any], set[Any]] = defaultdict(set)
        for write in writes:
            group = (write.feature_type_id, write.source_id)
            keep_refs[group].add(write.source_record_ref)
            keep_runs[group].add(write.ingestion_run_id)
        for row_id, row in list(self._rows.items()):
            if not row.is_current:
                continue
            group = (row.feature_type_id, row.source_id)
            refs = keep_refs.get(group)
            if refs is None:
                continue  # group not touched by this batch
            if row.source_record_ref in refs:
                continue  # re-emitted this batch → keep
            if row.ingestion_run_id in keep_runs[group]:
                continue  # same ingestion run (incremental sibling) → keep
            self._rows[row_id] = row.model_copy(
                update={"valid_to": now, "is_current": False}
            )

        return inserted

    def get(
        self,
        feature_id: FeatureId,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> FeatureRow:
        baseline: FeatureRow | None = self._rows.get(feature_id)
        if scenario_id is None:
            if baseline is None:
                raise NotFoundError(str(feature_id))
            return baseline
        assert self._scenarios is not None, "scenario repo not bound"
        resolved = apply_feature_get_overlay(
            baseline=baseline,
            feature_id=feature_id,
            scenarios=self._scenarios,
            scenario_id=scenario_id,
        )
        if resolved is None:
            raise NotFoundError(str(feature_id))
        return resolved

    def list_current_features(
        self,
        *,
        feature_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[FeatureRow]:
        rows = [r for r in self._rows.values() if r.is_current]
        if feature_type_slug is not None:
            rows = [r for r in rows if r.type_slug == feature_type_slug]

        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            rows = apply_feature_overlay(
                baseline=rows,
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                feature_type_slug=feature_type_slug,
            )

        rows.sort(key=lambda r: (r.created_at, str(r.id)))

        if cursor is not None:
            for index, row in enumerate(rows):
                if str(row.id) == cursor:
                    rows = rows[index + 1 :]
                    break
            else:
                return []

        if limit is not None:
            rows = rows[:limit]
        return rows

    def count_current_features_by_type(
        self,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> list[FeatureCountRow]:
        from collections import Counter

        features = self.list_current_features(scenario_id=scenario_id)
        counts = Counter(f.type_slug for f in features)
        return [
            FeatureCountRow(type_slug=slug, count=count)
            for slug, count in sorted(counts.items())
        ]

    def list_current_features_geojson(
        self,
        *,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        limit: int | None = None,
        include_observations: list[str] | None = None,
    ) -> list[FeatureGeoJSONRow]:
        # GeoJSON serialization is DuckDB-native (``ST_AsGeoJSON``). The
        # in-memory backend is a test double with no spatial deps and
        # stores geometry as opaque WKB-hex — serialization is DuckDB-only
        # (see docs/architecture/03_STORAGE_ABSTRACTION.md). Production
        # runs on DuckDB; contract tests skip this on memory.
        raise NotImplementedError(
            "list_current_features_geojson is DuckDB-only; the in-memory "
            "backend does not serialize geometry. Use the DuckDB backend."
        )

    def read_layer_tile(
        self,
        *,
        type_slug: str,
        z: int,
        x: int,
        y: int,
        scenario_id: ScenarioId | None = None,
        extent: int = 4096,
        buffer: int = 64,
        simplify_tolerance_m: float | None = None,
        include_observation: str | None = None,
    ) -> bytes | None:
        # MVT generation is DuckDB-native (ST_AsMVT). The in-memory test double
        # has no spatial engine — tiles are DuckDB-only (production runs on
        # DuckDB; contract tests skip this on memory).
        raise NotImplementedError(
            "read_layer_tile is DuckDB-only; the in-memory backend does not "
            "generate vector tiles. Use the DuckDB backend."
        )


__all__ = ["InMemoryFeatureRepository"]
