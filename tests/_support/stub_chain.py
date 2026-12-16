"""A minimal stub loader chain for orchestration-plumbing tests.

Why: with OSM mandatory, every real apply resolves the full 8-loader chain.
Orchestration *plumbing* tests (run/task state, SSE, idempotency, cancel,
resume) don't care which loaders run — they care that the orchestrator wires a
DAG, runs tasks, emits events, and aggregates status. Running the real OSM
chain there would need real geodata and be slow/brittle. So we drive the
orchestrator with two trivial derived loaders instead — the standard
"stub work-units" pattern (Airflow EmptyOperator / Dagster stub ops), and the
same fake-`@source_loader` shape already used across the repo's loader/DAG
tests, consolidated here.

Two seams:
- Direct-`Orchestrator` tests: pass ``loader_classes=stub_loader_chain(seeded)``.
- HTTP ``/apply`` tests: the ``stub_apply_chain`` fixture (in ``tests/e2e/
  conftest.py``) monkeypatches ``resolve_apply_args`` to return these.

Real full-chain fidelity lives elsewhere (Tier-4 ``test_osm_auto_fetch`` +
the real-chain integration tests), so stubbing here loses no coverage.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from ghsci.loaders import CuratedWriteBatch, LoaderContext, source_loader
from ghsci.storage.interfaces.feature import FeatureWrite

# Unit-square polygon WKB — a GEOS-valid CLOSED ring, because real indicator
# kernels (e.g. ``population_per_sqkm``) compute areas over these geometries
# in indicator-run e2e tests. (The similar constant in the storage-contract
# tests is only ever stored/echoed, so validity doesn't matter there.)
_POLY_WKB_HEX = (
    "0103000000010000000500000000000000000000000000000000000000"
    "000000000000F03F0000000000000000000000000000F03F000000000000F03F"
    "0000000000000000000000000000F03F00000000000000000000000000000000"
)

# Stub chain length with no indicators scheduled → total tasks == this. Tests
# assert against this constant instead of a hardcoded number, so a growing real
# chain never churns them.
STUB_LOADER_COUNT = 2


@contextmanager
def isolate_loaders() -> Iterator[None]:
    """Save/clear/restore the global loader registry so stub ``@source_loader``
    classes registered for a test don't leak (mirrors the existing
    ``_isolate_loaders`` fixtures in the loader/DAG/orchestrator tests)."""
    from ghsci.loaders import loader_registry

    saved = dict(loader_registry._loaders)  # noqa: SLF001
    loader_registry._loaders.clear()  # noqa: SLF001
    try:
        yield
    finally:
        loader_registry._loaders.clear()  # noqa: SLF001
        loader_registry._loaders.update(saved)  # noqa: SLF001


def seed_backend_for_stub_chain(backend: Any) -> dict[str, Any]:
    """Register the feature types + source rows the stub chain writes against.
    Idempotent (upsert / register-or-get), so repeated applies in one test are
    fine. Returns the ids the stub loaders + ``ResolvedApplyArgs`` reference."""
    region_ft = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    grid_ft = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
        # grid_cell's direct parent is the region — matches the real loader chain
        # so region-grain indicators that group grid_cell→region (e.g.
        # ``pop_per_sqkm``, Family 5) validate + resolve (empty without
        # containment edges, which the stub doesn't write).
        parent_type_slug="region",
    )
    citation = {
        "title": "stub",
        "attribution": "stub",
        "license": "CC0-1.0",
        "citations": ["stub"],
    }
    region_src = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="stub",
        storage_type="vector",
        integration_role="region",
        loader="stub",
        upstream_version="v1",
        preset_id=None,
        citation=citation,
    )
    grid_src = backend.source_catalog.register_or_get_source(
        slot_name="grid_cells",
        provider="stub",
        storage_type="vector",
        integration_role="custom",
        loader="stub",
        upstream_version="v1",
        preset_id=None,
        citation=citation,
    )
    return {
        "region_ftype": region_ft.id,
        "grid_ftype": grid_ft.id,
        "region_src": region_src.id,
        "grid_src": grid_src.id,
    }


def stub_loader_chain(
    seeded: dict[str, Any], *, failing: bool = False, optional: bool = False
) -> list[type]:
    """Return ``[StubRegionLoader, StubGridLoader]`` bound to the seeded ids.

    ``failing=True`` makes the grid loader raise in ``derive`` — for plumbing
    tests that assert a loader failure marks the run failed + skips descendants.
    ``optional=True`` declares the grid loader ``required=False``.
    Register them in an isolated registry (see ``isolate_loaders``)."""

    @source_loader(
        provider="derived",
        integration_role="region",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["region"],
    )
    class _StubRegionLoader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=seeded["region_ftype"],
                        type_slug="region",
                        source_id=seeded["region_src"],
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref="r0",
                        valid_from=datetime.now(UTC),
                    )
                ]
            )

    @source_loader(
        provider="derived",
        integration_role="grid_cells",
        upstream_loaders=["region"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["grid_cell"],
        required=not optional,
    )
    class _StubGridLoader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            if failing:
                raise RuntimeError("stub grid loader: forced failure")
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=seeded["grid_ftype"],
                        type_slug="grid_cell",
                        source_id=seeded["grid_src"],
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref=f"cell_{i}",
                        attributes_json={"row": 0, "col": i},
                        valid_from=datetime.now(UTC),
                    )
                    for i in range(3)
                ]
            )

    return [_StubRegionLoader, _StubGridLoader]


def stub_apply_args(
    seeded: dict[str, Any], *, failing: bool = False, optional: bool = False
) -> dict[str, Any]:
    """The kwargs a ``ResolvedApplyArgs`` for the stub chain needs:
    ``loader_classes`` + the ``sources``/``params_by_role`` maps keyed by the
    loaders' integration roles. Apply runs are ingest-only — indicator
    computation is a separate ``indicator_computation`` run."""
    return {
        "loader_classes": stub_loader_chain(seeded, failing=failing, optional=optional),
        "sources": {"region": seeded["region_src"], "grid_cells": seeded["grid_src"]},
        "params_by_role": {"region": {}, "grid_cells": {}},
        "network_mode": "walking",
    }
