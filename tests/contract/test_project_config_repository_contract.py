"""Tier 3 — ``ProjectConfigRepository`` contract test.

Parameterized over ``[memory, duckdb]`` per ``15_TESTING.md``. M1 shipped
the memory implementation; M4's DuckDB adapter activates the duckdb
parameter — both backends now run identical assertions.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.settings import (
    CountryReference,
    CRSReference,
    ProjectConfig,
    RegionFromPlace,
)
from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.interfaces.project_config import (
    UnknownProjectError,
    UnknownSnapshotError,
)
from ghsci.testing import make_population_source, make_project_config


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def repo(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().project_config
    elif kind == "duckdb":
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
            yield backend.project_config
        finally:
            backend.close()
    else:  # pragma: no cover
        raise AssertionError(f"unknown backend: {kind}")


def _config(codename: str = "atlas") -> ProjectConfig:
    return make_project_config(
        name="Atlas",
        codename=codename,
        region=RegionFromPlace(query="Atlas, Mountains"),
        metric_crs=CRSReference(id="EPSG:32629"),
        country=CountryReference(code="MA"),
        population=make_population_source(preset="ghs_pop_2023a", params={}),
    )


@pytest.mark.contract
def test_create_snapshot_requires_known_project(repo: Any) -> None:
    with pytest.raises(UnknownProjectError):
        repo.create_snapshot(uuid4(), _config(), source="api", code_version="abc/0.1.0")


@pytest.mark.contract
def test_save_intent_then_create_snapshot(repo: Any) -> None:
    pid = uuid4()
    record = repo.save_intent(pid, _config())
    assert record.id == pid
    assert record.codename == "atlas"

    snapshot = repo.create_snapshot(
        pid, _config(), source="api", code_version="abc/0.1.0"
    )
    assert snapshot.project_id == pid
    assert snapshot.config_version == 1
    assert snapshot.config_hash
    assert snapshot.source == "api"


@pytest.mark.contract
def test_snapshot_idempotent_on_identical_config(repo: Any) -> None:
    pid = uuid4()
    repo.save_intent(pid, _config())
    cfg = _config()
    a = repo.create_snapshot(pid, cfg, source="api", code_version="abc/0.1.0")
    b = repo.create_snapshot(pid, cfg, source="api", code_version="abc/0.1.0")
    assert a.id == b.id
    assert a.config_version == b.config_version


@pytest.mark.contract
def test_distinct_configs_produce_distinct_snapshots(repo: Any) -> None:
    pid = uuid4()
    repo.save_intent(pid, _config())
    a = repo.create_snapshot(pid, _config(), source="api", code_version="abc/0.1.0")
    cfg2 = _config()
    cfg2 = cfg2.model_copy(update={"target_year": 2025})
    b = repo.create_snapshot(pid, cfg2, source="api", code_version="abc/0.1.0")
    assert a.id != b.id
    assert a.config_hash != b.config_hash
    assert b.config_version == a.config_version + 1


@pytest.mark.contract
def test_get_snapshot_unknown_raises(repo: Any) -> None:
    with pytest.raises(UnknownSnapshotError):
        repo.get_snapshot(uuid4())


@pytest.mark.contract
def test_snapshot_freezes_resolved_sources_against_catalog_mutation(
    repo: Any,
) -> None:
    """A snapshot's resolved metadata stays stable even if the bundled
    preset catalog is mutated upstream. Reports cite the snapshot's
    metadata, not the live registry's."""

    import json

    from ghsci.catalog import preset_registry

    pid = uuid4()
    repo.save_intent(pid, _config())
    snapshot = repo.create_snapshot(
        pid, _config(), source="api", code_version="abc/0.1.0"
    )
    resolved = json.loads(snapshot.resolved_sources_json)
    original_title = resolved["population"]["metadata"]["title"]

    # Mutate the in-process registry (simulating an app upgrade that
    # rewrites preset metadata). The snapshot must keep the original.
    bundled = preset_registry.get("ghs_pop_2023a")
    revised = bundled.model_copy(
        update={
            "metadata": bundled.metadata.model_copy(
                update={"title": "REVISED — DO NOT USE"}
            ),
        }
    )
    preset_registry._entries["ghs_pop_2023a"] = revised  # noqa: SLF001 — test-only
    try:
        rebuilt = repo.get_snapshot(snapshot.id)
        snapped = json.loads(rebuilt.resolved_sources_json)
        assert snapped["population"]["metadata"]["title"] == original_title
    finally:
        preset_registry._entries["ghs_pop_2023a"] = bundled  # noqa: SLF001


@pytest.mark.contract
def test_list_snapshots_newest_first(repo: Any) -> None:
    pid = uuid4()
    repo.save_intent(pid, _config())
    a = repo.create_snapshot(pid, _config(), source="api", code_version="abc/0.1.0")
    cfg2 = _config().model_copy(update={"target_year": 2025})
    b = repo.create_snapshot(pid, cfg2, source="api", code_version="abc/0.1.0")
    snapshots = repo.list_snapshots(pid)
    assert [s.id for s in snapshots] == [b.id, a.id]


# ---- Draft (work-in-progress) config -------------------------------


def _partial_draft(codename: str = "atlas") -> dict[str, Any]:
    """A deliberately INCOMPLETE config (no metric_crs / country /
    sources) — exactly what incremental authoring persists."""
    return {
        "name": "Atlas",
        "codename": codename,
        "region": {"kind": "bounds", "bbox": [1.0, 2.0, 3.0, 4.0]},
    }


@pytest.mark.contract
def test_save_draft_round_trips_partial_config(repo: Any) -> None:
    pid = uuid4()
    draft = _partial_draft()
    record = repo.save_draft(pid, name="Atlas", codename="atlas", config=draft)
    assert record.id == pid
    assert record.codename == "atlas"
    # A partial config (no metric_crs / sources) persists verbatim — the
    # whole point of the permissive draft path.
    assert repo.get_draft(pid) == draft


@pytest.mark.contract
def test_save_draft_overwrites_and_syncs_identity(repo: Any) -> None:
    pid = uuid4()
    repo.save_draft(pid, name="Atlas", codename="atlas", config=_partial_draft())
    updated = {"name": "Atlas 2", "codename": "atlas2", "target_year": 2030}
    repo.save_draft(pid, name="Atlas 2", codename="atlas2", config=updated)
    assert repo.get_draft(pid) == updated
    record = repo.get_project(pid)
    assert record.name == "Atlas 2"
    assert record.codename == "atlas2"


@pytest.mark.contract
def test_save_draft_keeps_codename_on_clash_instead_of_erroring(repo: Any) -> None:
    """A permissive draft autosave must NEVER fail when its codename collides
    with another project (the prior 500). It keeps the project's own codename
    and still saves the config — the intended codename rides in the draft and is
    resolved at apply."""
    p1, p2 = uuid4(), uuid4()
    repo.save_draft(p1, name="One", codename="shared", config=_partial_draft("a"))
    repo.save_draft(p2, name="Two", codename="two", config=_partial_draft("b"))

    # p2's draft tries to take p1's codename — must not raise.
    updated = {"name": "Two", "codename": "shared", "target_year": 2031}
    record = repo.save_draft(p2, name="Two", codename="shared", config=updated)

    # p2 keeps its own codename...
    assert record.codename == "two"
    assert repo.get_project(p2).codename == "two"
    # ...but the (permissive) config IS saved, intended codename and all.
    assert repo.get_draft(p2) == updated
    # p1 is untouched.
    assert repo.get_project(p1).codename == "shared"


@pytest.mark.contract
def test_save_draft_uniquifies_default_codename_on_insert(repo: Any) -> None:
    """Several BRAND-NEW projects sharing a default codename
    (``untitled-project``) must all save — the UNIQUE codename column would
    otherwise 500 the second one's first autosave, so the project row is never
    created and it reverts to defaults on reload. The insert uniquifies."""
    p1, p2, p3 = uuid4(), uuid4(), uuid4()
    r1 = repo.save_draft(p1, name="A", codename="untitled-project", config={})
    r2 = repo.save_draft(p2, name="B", codename="untitled-project", config={})
    r3 = repo.save_draft(p3, name="C", codename="untitled-project", config={})

    assert r1.codename == "untitled-project"
    assert r2.codename == "untitled-project-2"
    assert r3.codename == "untitled-project-3"
    # All three rows exist and persisted (no silent drop).
    assert {repo.get_project(p).codename for p in (p1, p2, p3)} == {
        "untitled-project",
        "untitled-project-2",
        "untitled-project-3",
    }


@pytest.mark.contract
def test_save_intent_rejects_duplicate_codename(repo: Any) -> None:
    """``save_intent`` is the COMMITTED (apply) path, where codename is a
    meaningful identity. A new project whose codename another project already
    holds is a typed 409 (``PreconditionFailedError``) — not a raw DuckDB
    UNIQUE 500 and not a silent overwrite. (Contrast ``save_draft`` above, which
    uniquifies for the permissive authoring path.) Inside ``open_apply_atomic``
    the raise rolls back the whole apply, so no orphan project is created."""
    p1, p2 = uuid4(), uuid4()
    repo.save_intent(p1, _config(codename="shared"))

    with pytest.raises(PreconditionFailedError):
        repo.save_intent(p2, _config(codename="shared"))

    # p1 is untouched; p2 was never created.
    assert repo.get_project(p1).codename == "shared"
    with pytest.raises(UnknownProjectError):
        repo.get_project(p2)


@pytest.mark.contract
def test_get_draft_unknown_returns_none(repo: Any) -> None:
    assert repo.get_draft(uuid4()) is None


@pytest.mark.contract
def test_list_projects_includes_drafted_projects(repo: Any) -> None:
    p1, p2 = uuid4(), uuid4()
    repo.save_draft(p1, name="A", codename="a", config=_partial_draft("a"))
    repo.save_draft(p2, name="B", codename="b", config=_partial_draft("b"))
    ids = {r.id for r in repo.list_projects()}
    assert ids == {p1, p2}


@pytest.mark.contract
def test_save_intent_project_has_no_draft(repo: Any) -> None:
    """save_intent persists identity only — it must not invent a draft."""
    pid = uuid4()
    repo.save_intent(pid, _config())
    assert repo.get_draft(pid) is None


@pytest.mark.contract
def test_delete_project_unknown_raises(repo: Any) -> None:
    with pytest.raises(UnknownProjectError):
        repo.delete_project(uuid4())


@pytest.mark.contract
def test_delete_project_removes_project_and_snapshots(repo: Any) -> None:
    pid = uuid4()
    repo.save_intent(pid, _config())
    snap = repo.create_snapshot(pid, _config(), source="api", code_version="v1")

    repo.delete_project(pid)

    with pytest.raises(UnknownProjectError):
        repo.get_project(pid)
    with pytest.raises(UnknownSnapshotError):
        repo.get_snapshot(snap.id)
    assert repo.list_snapshots(pid) == []
    assert pid not in {r.id for r in repo.list_projects()}
    # Re-delete is a clean 404 (no longer present), not a silent no-op.
    with pytest.raises(UnknownProjectError):
        repo.delete_project(pid)


@pytest.mark.contract
def test_delete_project_frees_codename_for_reuse(repo: Any) -> None:
    """A deleted project's codename is no longer taken — a new project can
    claim it (the UNIQUE constraint / uniquifier sees it as free)."""
    p1 = uuid4()
    repo.save_draft(
        p1, name="A", codename="reuse-me", config=_partial_draft("reuse-me")
    )
    repo.delete_project(p1)

    p2 = uuid4()
    rec = repo.save_draft(
        p2, name="A2", codename="reuse-me", config=_partial_draft("reuse-me")
    )
    assert rec.codename == "reuse-me"
