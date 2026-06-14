"""Shared seams for FeatureRelationship contract + adapter-parity tests.

Consolidates the feature-seeding + containment-write helpers that the
relationship contract test grew locally, and adds a tiny scenario DSL +
cross-backend runner used by ``test_adapter_parity`` to assert the memory
and duckdb adapters produce identical transitive-relationship reads for the
same write sequence.

The runner is deliberately black-box: it drives only the public
``FeatureRelationshipRepository`` surface and normalizes every read into
handle-space (features are referred to by stable string handles, not the
per-backend UUIDs), so the two adapters are directly comparable. Closure
depth/path are not on the public ``RelationshipRow`` — they are guarded
*observably* by probing reads at multiple ``max_depth`` values and after
retirement, which is the right altitude for a port-contract parity net.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipMetric,
    RelationshipWrite,
)

# A unit-square polygon (EPSG:4326) — geometry content is irrelevant to the
# relationship/closure logic under test; only feature identity matters.
POLY_WKB_HEX = (
    "0103000000010000000500000000000000000000000000000000000000"
    "000000000000F03F00000000000000000000000000000000000000000000F03F"
    "000000000000F03F0000000000000000000000000000F03F0000000000000000"
)

_CITATION = {
    "title": "x",
    "attribution": "x",
    "license": "x",
    "citations": ["x"],
}


# --------------------------------------------------------------------------- #
# Backend construction (mirrors the per-param fixture, but lets a single test  #
# open BOTH adapters to compare them).                                         #
# --------------------------------------------------------------------------- #


@contextmanager
def open_memory_backend() -> Iterator[Any]:
    from ghsci.storage.memory import MemoryBackend

    yield MemoryBackend().open_project_backend(ProjectId(uuid4()))


@contextmanager
def open_duckdb_backend(tmp_path: Any) -> Iterator[Any]:
    from ghsci.settings import DeploymentConfig
    from ghsci.storage.duckdb import DuckdbBackend

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    backend = DuckdbBackend(deployment)
    try:
        yield backend.open_project_backend(ProjectId(uuid4()))
    finally:
        backend.close()


# --------------------------------------------------------------------------- #
# Feature seeding (shared with test_feature_relationship_contract).            #
# --------------------------------------------------------------------------- #


def seed_group(
    backend: Any, handles: Sequence[str], *, type_slug: str
) -> tuple[list[FeatureId], FeatureTypeId, DataSourceId, IngestionRunId]:
    """Insert one feature per ``handle`` under a per-slug ``feature_type`` and a
    shared source; return ids in handle order plus the (ftype, source, run)
    context (needed to re-apply/orphan that group later)."""
    ftype = backend.feature_type.upsert_feature_type(
        type_slug=type_slug,
        name=type_slug,
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION,
    )
    run = IngestionRunId(uuid4())
    rows = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug=type_slug,
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=POLY_WKB_HEX,
                source_record_ref=h,
                valid_from=datetime.now(UTC),
            )
            for h in handles
        ]
    )
    return [r.id for r in rows], ftype.id, source.id, run


def seed_features(
    backend: Any, *, count: int = 4, type_slug: str = "grid_cell"
) -> tuple[list[FeatureId], FeatureTypeId, DataSourceId, IngestionRunId]:
    """Back-compat shim for the contract test: seed ``count`` ``f_<i>`` features."""
    return seed_group(backend, [f"f_{i}" for i in range(count)], type_slug=type_slug)


def containment(
    parent: FeatureId, child: FeatureId, *, run_id: IngestionRunId
) -> RelationshipWrite:
    return RelationshipWrite(
        parent_feature_id=parent,
        child_feature_id=child,
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=run_id,
        valid_from=datetime.now(UTC),
    )


# --------------------------------------------------------------------------- #
# Scenario DSL + cross-backend runner.                                         #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Edge:
    """One relationship write, endpoints named by handle."""

    parent: str
    child: str
    kind: RelationshipKind = "spatial_containment"
    metric: RelationshipMetric | None = None
    distance_m: float | None = None


@dataclass(frozen=True)
class Write:
    """A single ``bulk_upsert_current_relationships`` call (one batch)."""

    edges: tuple[Edge, ...]
    raises: type[Exception] | None = None


@dataclass(frozen=True)
class Reseed:
    """Re-apply the features of ``type_slug`` with a new handle set, retiring
    the prior set (full-set replacement per (feature_type, source)) — the
    orphaning re-apply that the endpoint-validity sweep must handle."""

    type_slug: str
    new_handles: tuple[str, ...]


Step = Write | Reseed


@dataclass(frozen=True)
class Scenario:
    id: str
    features: tuple[tuple[str, str], ...]  # (handle, type_slug)
    steps: tuple[Step, ...] = field(default_factory=tuple)


# Normalized read = the stable, id-free shape of a RelationshipRow, with
# feature ids translated to handles so the two backends are comparable.
_NormRow = tuple[str, str, str, str | None, float | None]
_Probes = dict[tuple[Any, ...], list[_NormRow] | _NormRow | None]


def _norm(rows: Any, fid_to_handle: dict[FeatureId, str]) -> list[_NormRow]:
    return sorted(
        (
            fid_to_handle.get(r.parent_feature_id, str(r.parent_feature_id)),
            fid_to_handle.get(r.child_feature_id, str(r.child_feature_id)),
            r.relationship_kind,
            r.relationship_metric,
            r.distance_m,
        )
        for r in rows
    )


def _norm_one(row: Any, fid_to_handle: dict[FeatureId, str]) -> _NormRow | None:
    if row is None:
        return None
    return (
        fid_to_handle.get(row.parent_feature_id, str(row.parent_feature_id)),
        fid_to_handle.get(row.child_feature_id, str(row.child_feature_id)),
        row.relationship_kind,
        row.relationship_metric,
        row.distance_m,
    )


def run_scenario(backend: Any, scenario: Scenario) -> tuple[list[str | None], _Probes]:
    """Drive ``scenario`` against one backend; return (per-step raise outcomes,
    normalized read probes). The probes/raises of two backends are compared
    for equality by the parity test."""
    by_slug: dict[str, list[str]] = {}
    for handle, slug in scenario.features:
        by_slug.setdefault(slug, []).append(handle)

    handle_to_fid: dict[str, FeatureId] = {}
    slug_ctx: dict[str, tuple[FeatureTypeId, DataSourceId]] = {}
    for slug, handles in by_slug.items():
        fids, ftype, src, _ = seed_group(backend, handles, type_slug=slug)
        slug_ctx[slug] = (ftype, src)
        handle_to_fid.update(dict(zip(handles, fids, strict=True)))

    rel_run = IngestionRunId(uuid4())  # id-free in the normalized output
    type_slugs = set(by_slug)
    kinds: set[str] = set()
    raised: list[str | None] = []

    for step in scenario.steps:
        if isinstance(step, Reseed):
            ftype, src = slug_ctx[step.type_slug]
            run = IngestionRunId(uuid4())
            rows = backend.feature.bulk_insert_features(
                [
                    FeatureWrite(
                        feature_type_id=ftype,
                        type_slug=step.type_slug,
                        source_id=src,
                        ingestion_run_id=run,
                        geometry_wkb_hex=POLY_WKB_HEX,
                        source_record_ref=h,
                        valid_from=datetime.now(UTC),
                    )
                    for h in step.new_handles
                ]
            )
            handle_to_fid.update(
                dict(zip(step.new_handles, [r.id for r in rows], strict=True))
            )
            continue

        for e in step.edges:
            kinds.add(e.kind)
        writes = [
            RelationshipWrite(
                parent_feature_id=handle_to_fid[e.parent],
                child_feature_id=handle_to_fid[e.child],
                relationship_kind=e.kind,
                relationship_metric=e.metric,
                distance_m=e.distance_m,
                derived_from_ingestion_run_id=rel_run,
                valid_from=datetime.now(UTC),
            )
            for e in step.edges
        ]
        rel = backend.feature_relationship
        if step.raises is not None:
            try:
                rel.bulk_upsert_current_relationships(writes)
            except step.raises as exc:
                raised.append(type(exc).__name__)
            else:
                raised.append("<did-not-raise>")
        else:
            rel.bulk_upsert_current_relationships(writes)
            raised.append(None)

    fid_to_handle = {fid: h for h, fid in handle_to_fid.items()}
    probes = _probe(backend, handle_to_fid, type_slugs, kinds, fid_to_handle, scenario)
    return raised, probes


def _probe(
    backend: Any,
    handle_to_fid: dict[str, FeatureId],
    type_slugs: set[str],
    kinds: set[str],
    fid_to_handle: dict[FeatureId, str],
    scenario: Scenario,
) -> _Probes:
    rel = backend.feature_relationship
    out: _Probes = {}

    # Transitive containment reads (depth-sensitive → probe all + max_depth=1).
    for h, fid in sorted(handle_to_fid.items()):
        for kind in sorted(k for k in kinds if k == "spatial_containment"):
            out[("desc", h, kind, "all")] = _norm(
                rel.list_descendants_of(fid, relationship_kind=kind), fid_to_handle
            )
            out[("desc", h, kind, "d1")] = _norm(
                rel.list_descendants_of(fid, relationship_kind=kind, max_depth=1),
                fid_to_handle,
            )
            out[("anc", h, kind)] = _norm(
                rel.list_ancestors_of(fid, relationship_kind=kind), fid_to_handle
            )
            out[("child", h, kind)] = _norm(
                rel.list_children_of(fid, relationship_kind=kind), fid_to_handle
            )
            out[("parent", h, kind)] = _norm_one(
                rel.list_parent_of(fid, relationship_kind=kind), fid_to_handle
            )

    # Bulk-of-kind reads (gate both endpoints on feature.is_current).
    for slug in sorted(type_slugs):
        for kind in sorted(kinds):
            out[("bykind", slug, kind)] = _norm(
                rel.list_relationships_by_kind(
                    relationship_kind=kind, child_type_slug=slug
                ),
                fid_to_handle,
            )

    # Proximity reads (only for proximity edges present in the scenario).
    prox = {
        (e.kind, e.metric)
        for st in scenario.steps
        if isinstance(st, Write)
        for e in st.edges
        if e.metric is not None
    }
    for h, fid in sorted(handle_to_fid.items()):
        for kind, metric in sorted(prox):
            out[("prox", h, kind, metric)] = _norm(
                rel.list_proximate(
                    source_feature_id=fid,
                    relationship_kind=kind,
                    relationship_metric=metric,
                    max_distance_m=1e9,
                ),
                fid_to_handle,
            )

    return out
