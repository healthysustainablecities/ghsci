"""The runner pins every source a loader reads, part by part, and hands those
pins back on an ordinary rerun (fake two-part loader, no network)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from ghsci.cache.sources import SourceCatalog
from ghsci.domain import SourceUpdateMode
from ghsci.loaders import CuratedWriteBatch, LoaderContext, LoaderRunner, source_loader
from ghsci.loaders.registry import LoaderRegistryError
from ghsci.loaders.types import ResolvedSource
from ghsci.performance import TaskPerformanceRecorder, bind_task_performance
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.sqlite._serde import to_timestamp_text
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.transaction import atomic
from tests._support.duckdb_backend import duckdb_backend
from tests.unit.test_loader_runner import (
    _POLY_WKB_HEX,
    _isolate_loaders,  # noqa: F401 - autouse fixture
    _seed_feature_type_and_source,
)

ROLE = "two_parts"


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")

    b_key: str = "b1"
    parts: list[str] = ["a", "b"]
    fail: bool = False
    # Misbehaving hooks: an extra part, or part "a" stored under another key.
    resolve_extra: bool = False
    resolve_wrong_key: bool = False


class _Fake:
    """Upstream identities per part, the hook's calls, and the loader."""

    def __init__(self, ftype_id: Any, src_id: Any) -> None:
        self.upstream = {"a": "a-v1", "b": "b-v1"}
        self.pinned_seen: list[dict[str, ResolvedSource]] = []
        fake = self

        @source_loader(
            provider="derived",
            integration_role=ROLE,
            upstream_loaders=[],
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
            produces_feature_types=["thing"],
            parameters=_Params,
        )
        class _Loader:
            @classmethod
            def source_selector(cls, params: dict[str, Any]) -> dict[str, str]:
                p = _Params.model_validate(params)
                keys = {"a": "ka", "b": f"kb-{p.b_key}"}
                return {part: keys[part] for part in p.parts}

            @classmethod
            def resolve_source_with_context(
                cls,
                params: dict[str, Any],
                *,
                cache_catalog_path: Path | None,
                cache_enabled: bool,
                source_update_mode: SourceUpdateMode,
                pinned: Mapping[str, ResolvedSource],
            ) -> dict[str, ResolvedSource]:
                fake.pinned_seen.append(dict(pinned))
                p = _Params.model_validate(params)
                selectors = cls.source_selector(params)
                if p.resolve_extra:
                    selectors["c"] = "kc"
                    fake.upstream["c"] = "c-v1"
                if p.resolve_wrong_key:
                    selectors["a"] = "not-ka"
                return {
                    part: pinned.get(part)
                    or ResolvedSource(
                        source_key=key,
                        provider="fake",
                        source_uri=f"fake://{part}",
                        identity_sha256=fake.upstream[part],
                        resolved_at=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                    for part, key in selectors.items()
                }

            def derive(
                self, ctx: LoaderContext, upstreams: dict[str, Any]
            ) -> CuratedWriteBatch:
                if _Params.model_validate(ctx.params).fail:
                    raise RuntimeError("derive failed")
                return CuratedWriteBatch(
                    features=[
                        FeatureWrite(
                            feature_type_id=ftype_id,
                            type_slug="thing",
                            source_id=src_id,
                            ingestion_run_id=ctx.ingestion_run_id,
                            geometry_wkb_hex=_POLY_WKB_HEX,
                            source_record_ref="t0",
                            valid_from=datetime.now(UTC),
                        )
                    ]
                )

        self.loader = _Loader
        self.src_id = src_id


@pytest.fixture
def env(tmp_path: Path) -> Iterator[dict[str, Any]]:
    project_id = ProjectId(uuid4())
    catalog_path = tmp_path / "control.sqlite"
    plane = SqliteControlPlane(catalog_path)
    with atomic(plane._con):  # noqa: SLF001 - a bare control-plane project row
        plane._con.execute(  # noqa: SLF001
            "INSERT INTO projects (id, codename, name, created_at) VALUES (?,?,?,?)",
            (
                str(project_id),
                str(project_id)[:8],
                "P",
                to_timestamp_text(datetime.now(UTC)),
            ),
        )
    with duckdb_backend(tmp_path) as db:
        backend = db.open_project_backend(project_id)
        ftype, src = _seed_feature_type_and_source(
            backend, type_slug="thing", slot_name=ROLE
        )
        yield {
            "backend": backend,
            "project_id": project_id,
            "catalog_path": catalog_path,
            "fake": _Fake(ftype.id, src.id),
            "tmp_path": tmp_path,
        }
    plane.close()


def _run(
    env: dict[str, Any],
    *,
    mode: SourceUpdateMode = "use_available",
    cache_enabled: bool = True,
    **params: Any,
) -> TaskPerformanceRecorder:
    recorder = TaskPerformanceRecorder()
    runner = LoaderRunner(
        project_backend=env["backend"],
        project_id=env["project_id"],
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        phase_run_id=RunId(uuid4()),
        scratch_dir=env["tmp_path"] / "scratch",
        cache_catalog_path=env["catalog_path"],
        cache_enabled=cache_enabled,
        source_update_mode=mode,
    )
    fake: _Fake = env["fake"]
    with bind_task_performance(recorder):
        runner.run(
            [fake.loader], sources={ROLE: fake.src_id}, params_by_role={ROLE: params}
        )
    return recorder


def _pins(env: dict[str, Any]) -> dict[str, str]:
    catalog = SourceCatalog(env["catalog_path"])
    try:
        return {
            pin.source_part: pin.identity_sha256
            for pin in catalog.list_project_sources(str(env["project_id"]), ROLE)
        }
    finally:
        catalog.close()


def test_ordinary_rerun_reads_its_pins(env: dict[str, Any]) -> None:
    fake: _Fake = env["fake"]
    _run(env)
    fake.upstream["b"] = "b-v2"

    recorder = _run(env)

    assert {p: rs.identity_sha256 for p, rs in fake.pinned_seen[1].items()} == {
        "a": "a-v1",
        "b": "b-v1",
    }
    assert recorder.snapshot().counters.get("reused_ingestion") == 1
    assert _pins(env) == {"a": "a-v1", "b": "b-v1"}


def test_changed_selector_resolves_afresh(env: dict[str, Any]) -> None:
    fake: _Fake = env["fake"]
    _run(env)
    _run(env, b_key="b2", parts=["b"])

    assert fake.pinned_seen[1] == {}


def test_check_for_updates_moves_the_pin(env: dict[str, Any]) -> None:
    fake: _Fake = env["fake"]
    _run(env)
    fake.upstream["b"] = "b-v2"

    recorder = _run(env, mode="check_for_updates")

    assert fake.pinned_seen[1] == {}
    assert _pins(env) == {"a": "a-v1", "b": "b-v2"}
    assert recorder.snapshot().counters.get("source_pin_moved") == 1


def test_failed_step_keeps_its_pin(env: dict[str, Any]) -> None:
    fake: _Fake = env["fake"]
    _run(env)
    fake.upstream["b"] = "b-v2"

    with pytest.raises(RuntimeError, match="derive failed"):
        _run(env, mode="check_for_updates", fail=True)

    assert _pins(env) == {"a": "a-v1", "b": "b-v1"}


def test_pins_are_written_with_the_cache_off(env: dict[str, Any]) -> None:
    _run(env, cache_enabled=False)

    assert _pins(env) == {"a": "a-v1", "b": "b-v1"}


def test_a_removed_part_loses_its_pin(env: dict[str, Any]) -> None:
    _run(env)
    _run(env, parts=["a"])

    assert _pins(env) == {"a": "a-v1"}


@pytest.mark.parametrize(
    ("params", "part"),
    [({"resolve_extra": True}, "'c'"), ({"resolve_wrong_key": True}, "'a'")],
)
def test_a_hook_that_strays_from_its_selector_fails(
    env: dict[str, Any], params: dict[str, Any], part: str
) -> None:
    """Pins are found by selector and stored by source_key: a mismatch would
    make every rerun resolve again, silently."""
    with pytest.raises(LoaderRegistryError, match=f"_Loader.*{part}"):
        _run(env, **params)
    assert _pins(env) == {}


def test_a_pin_holds_the_raw_bytes_it_resolved_to(env: dict[str, Any]) -> None:
    """The stored ``ResolvedSource`` is the whole pin: the raw SHA-256 the step
    landed (OSM's extract) is in it, not in the row's column alone."""
    runner = LoaderRunner(
        project_backend=env["backend"],
        project_id=env["project_id"],
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        phase_run_id=RunId(uuid4()),
        scratch_dir=env["tmp_path"] / "scratch",
        cache_catalog_path=env["catalog_path"],
    )
    source = ResolvedSource(
        source_key="k",
        provider="fake",
        source_uri="fake://",
        identity_sha256="id",
        resolved_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    runner._pin_source(  # noqa: SLF001
        SimpleNamespace(resolved_sources={"": source}, selectors={"": "k"}),  # type: ignore[arg-type]
        SimpleNamespace(integration_role=ROLE),  # type: ignore[arg-type]
        SimpleNamespace(content_sha256="raw"),
    )
    catalog = SourceCatalog(env["catalog_path"])
    try:
        (pin,) = catalog.list_project_sources(str(env["project_id"]), ROLE)
    finally:
        catalog.close()
    assert pin.resolved_json is not None
    assert pin.content_sha256 == "raw"
    resolved = ResolvedSource.model_validate_json(pin.resolved_json)
    assert resolved.content_sha256 == "raw"
