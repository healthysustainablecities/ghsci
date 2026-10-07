"""Tier 3 — ``ProjectConfigRepository`` contract test.

Runs against **both** control-plane backends. DuckDB is the current one;
SQLite is the one the global tier is moving to
(``docs/adr/0003-server-owned-project-workflow.md`` §6.3), and the move is only
safe if the same contract holds on both before anything switches over.

The project *analytical* tier is unaffected and stays DuckDB-only per
``docs/adr/0001-eliminate-in-memory-storage-adapter.md``.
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
from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.interfaces.project_config import (
    UnknownProjectError,
    UnknownSnapshotError,
)
from ghsci.testing import make_population_source, make_project_config
from tests._support.control_plane import CONTROL_PLANE_BACKENDS, control_plane


@pytest.fixture(params=CONTROL_PLANE_BACKENDS)
def repo(request: Any, tmp_path: Path) -> Iterator[Any]:
    with control_plane(request.param, tmp_path) as backend:
        yield backend.project_config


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
def test_transfer_publishes_owner_and_rewritten_draft_atomically(repo: Any) -> None:
    pid = uuid4()
    alice, bob = str(uuid4()), str(uuid4())
    old = {"codename": "atlas", "region": {"path": "/uploads/a.gpkg"}}
    new = {"codename": "atlas", "region": {"path": "/uploads/b.gpkg"}}
    repo.save_draft(
        pid,
        name="Atlas",
        codename="atlas",
        config=old,
        create_if_absent=True,
        owner_id=alice,
    )

    repo.transfer_owner_and_draft(pid, owner_id=bob, config=new)

    assert repo.get_project(pid).owner_id == bob
    assert repo.get_draft(pid) == new


@pytest.mark.contract
def test_transfer_codename_conflict_rolls_back_owner_and_draft(repo: Any) -> None:
    source, occupied = uuid4(), uuid4()
    alice, bob = str(uuid4()), str(uuid4())
    original = {"codename": "atlas", "region": {"path": "/uploads/a.gpkg"}}
    rewritten = {"codename": "atlas", "region": {"path": "/uploads/b.gpkg"}}
    repo.save_draft(
        source,
        name="Alice Atlas",
        codename="atlas",
        config=original,
        create_if_absent=True,
        owner_id=alice,
    )
    repo.save_draft(
        occupied,
        name="Bob Atlas",
        codename="atlas",
        config={"codename": "atlas"},
        create_if_absent=True,
        owner_id=bob,
    )

    with pytest.raises(PreconditionFailedError):
        repo.transfer_owner_and_draft(source, owner_id=bob, config=rewritten)

    assert repo.get_project(source).owner_id == alice
    assert repo.get_draft(source) == original


@pytest.mark.contract
def test_adoption_leaves_excepted_codenames_unowned(repo: Any) -> None:
    """The cutover backfill skips the built-in fixture, whose codename the
    administrator's own copy shares. Adopting it as well broke the per-owner
    codename key and rolled the whole adoption back."""
    admin, other = str(uuid4()), str(uuid4())
    fixture, copy, legacy = uuid4(), uuid4(), uuid4()
    for pid, codename, owner in (
        (fixture, "atlas", None),
        (copy, "atlas", admin),
        (legacy, "dublin", None),
    ):
        repo.save_draft(
            pid,
            name=codename,
            codename=codename,
            config={"codename": codename},
            create_if_absent=True,
            owner_id=owner,
        )

    adopted = repo.adopt_unowned_projects(admin, except_codenames=frozenset({"atlas"}))

    assert adopted == 1
    assert repo.get_project(legacy).owner_id == admin
    assert repo.get_project(fixture).owner_id is None
    # An empty exception set is valid SQL on every adapter.
    assert repo.adopt_unowned_projects(other, except_codenames=frozenset()) == 1
    assert repo.get_project(fixture).owner_id == other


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
    record = repo.save_draft(
        pid, name="Atlas", codename="atlas", config=draft, create_if_absent=True
    )
    assert record.id == pid
    assert record.codename == "atlas"
    # A partial config (no metric_crs / sources) persists verbatim — the
    # whole point of the permissive draft path.
    assert repo.get_draft(pid) == draft


@pytest.mark.contract
def test_save_draft_overwrites_and_syncs_identity(repo: Any) -> None:
    pid = uuid4()
    repo.save_draft(
        pid,
        name="Atlas",
        codename="atlas",
        config=_partial_draft(),
        create_if_absent=True,
    )
    updated = {"name": "Atlas 2", "codename": "atlas2", "target_year": 2030}
    repo.save_draft(
        pid, name="Atlas 2", codename="atlas2", config=updated, create_if_absent=True
    )
    assert repo.get_draft(pid) == updated
    record = repo.get_project(pid)
    assert record.name == "Atlas 2"
    assert record.codename == "atlas2"


@pytest.mark.contract
def test_save_draft_keeps_codename_on_clash_and_rewrites_the_draft(
    repo: Any,
) -> None:
    """A permissive draft autosave must NEVER fail when its codename collides
    with another project (the prior 500). It keeps the project's own codename —
    and the stored draft says so too. The row and the draft agreeing on
    identity is the invariant: the apply path refuses a codename the row does
    not hold (``codenames.py`` documents the refusal), so a draft carrying the
    clashing request verbatim made the project permanently unrunnable. The rest
    of the config is saved untouched."""
    p1, p2 = uuid4(), uuid4()
    repo.save_draft(
        p1,
        name="One",
        codename="shared",
        config=_partial_draft("a"),
        create_if_absent=True,
    )
    repo.save_draft(
        p2,
        name="Two",
        codename="two",
        config=_partial_draft("b"),
        create_if_absent=True,
    )

    # p2's draft tries to take p1's codename — must not raise.
    updated = {"name": "Two", "codename": "shared", "target_year": 2031}
    record = repo.save_draft(
        p2, name="Two", codename="shared", config=updated, create_if_absent=True
    )

    # p2 keeps its own codename...
    assert record.codename == "two"
    assert repo.get_project(p2).codename == "two"
    # ...and the draft agrees with the row, with the rest of the config saved.
    assert repo.get_draft(p2) == {**updated, "codename": "two"}
    # p1 is untouched.
    assert repo.get_project(p1).codename == "shared"


@pytest.mark.contract
def test_save_draft_uniquifies_default_codename_on_insert(repo: Any) -> None:
    """Several BRAND-NEW projects sharing a default codename
    (``untitled-project``) must all save — the UNIQUE codename column would
    otherwise 500 the second one's first autosave, so the project row is never
    created and it reverts to defaults on reload. The insert uniquifies."""
    p1, p2, p3 = uuid4(), uuid4(), uuid4()
    r1 = repo.save_draft(
        p1, name="A", codename="untitled-project", config={}, create_if_absent=True
    )
    r2 = repo.save_draft(
        p2, name="B", codename="untitled-project", config={}, create_if_absent=True
    )
    r3 = repo.save_draft(
        p3, name="C", codename="untitled-project", config={}, create_if_absent=True
    )

    assert r1.codename == "untitled-project"
    assert r2.codename == "untitled-project_2"
    assert r3.codename == "untitled-project_3"
    # All three rows exist and persisted (no silent drop).
    assert {repo.get_project(p).codename for p in (p1, p2, p3)} == {
        "untitled-project",
        "untitled-project_2",
        "untitled-project_3",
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
    repo.save_draft(
        p1, name="A", codename="a", config=_partial_draft("a"), create_if_absent=True
    )
    repo.save_draft(
        p2, name="B", codename="b", config=_partial_draft("b"), create_if_absent=True
    )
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
        p1,
        name="A",
        codename="reuse-me",
        config=_partial_draft("reuse-me"),
        create_if_absent=True,
    )
    repo.delete_project(p1)

    p2 = uuid4()
    rec = repo.save_draft(
        p2,
        name="A2",
        codename="reuse-me",
        config=_partial_draft("reuse-me"),
        create_if_absent=True,
    )
    assert rec.codename == "reuse-me"


@pytest.mark.contract
def test_save_draft_refuses_to_create_without_explicit_intent(repo: Any) -> None:
    """Creation is an intent, not a fallback.

    This was an unconditional upsert, so a draft save against an id with no row
    conjured the project into existence. Every writer inherited that: a stale
    resume pointer, or an autosave in a tab left open across a delete, brought
    the project back under whatever blank defaults the client happened to hold —
    which is how a deleted project reappeared named "Untitled project".
    """
    pid = uuid4()
    with pytest.raises(NotFoundError):
        repo.save_draft(pid, name="Ghost", codename="ghost", config={"a": 1})
    # And nothing was left behind by the refusal.
    assert repo.get_draft(pid) is None
    assert all(p.id != pid for p in repo.list_projects())


@pytest.mark.contract
def test_save_draft_updates_an_existing_project_without_create_intent(
    repo: Any,
) -> None:
    """The autosave path: no create intent, and it must keep working. Refusing
    unknown ids must not start refusing ordinary edits."""
    pid = uuid4()
    repo.save_draft(
        pid,
        name="Atlas",
        codename="atlas",
        config=_partial_draft(),
        create_if_absent=True,
    )
    updated = {"name": "Atlas", "codename": "atlas", "target_year": 2031}
    record = repo.save_draft(pid, name="Atlas", codename="atlas", config=updated)
    assert record.id == pid
    assert repo.get_draft(pid) == updated


@pytest.mark.contract
def test_save_draft_refuses_again_after_the_project_is_deleted(repo: Any) -> None:
    """The delete-then-autosave race, end to end: once deleted, a save that does
    not carry create intent must not resurrect the row."""
    pid = uuid4()
    repo.save_draft(
        pid,
        name="Atlas",
        codename="atlas",
        config=_partial_draft(),
        create_if_absent=True,
    )
    repo.delete_project(pid)

    with pytest.raises(NotFoundError):
        repo.save_draft(
            pid, name="Atlas", codename="atlas", config={"target_year": 2032}
        )
    assert all(p.id != pid for p in repo.list_projects())


@pytest.mark.contract
def test_a_uniquified_codename_is_written_into_the_draft_too(repo: Any) -> None:
    """The column and the draft must agree, or the project can never be applied.

    ``free_codename`` uniquifies the UNIQUE column when a codename is taken —
    ``turin`` becomes ``turin_2``. It used to leave the caller's draft saying
    ``turin`` while the row said ``turin_2``, and the apply path treats
    codename/name as immutable post-creation: it compares the stored row
    against the config being applied and refuses. So the project failed on
    EVERY run, permanently, with an "already exists" error naming a codename
    the user never chose and could not find.

    Latent while collisions were rare. Owner scoping made it routine — the
    project you collide with now belongs to someone else and is invisible to
    you, so there is nothing on screen to explain the suffix.
    """

    first, second = uuid4(), uuid4()
    repo.save_draft(
        first,
        name="Turin",
        codename="turin",
        config={"codename": "turin"},
        create_if_absent=True,
    )

    record = repo.save_draft(
        second,
        name="Turin",
        codename="turin",
        config={"codename": "turin"},
        create_if_absent=True,
    )

    assert record.codename == "turin_2"
    assert repo.get_draft(second)["codename"] == "turin_2"


@pytest.mark.contract
def test_an_uncontested_codename_leaves_the_draft_untouched(repo: Any) -> None:
    """No collision, no rewrite — the draft is the user's document."""

    pid = uuid4()
    repo.save_draft(
        pid,
        name="Turin",
        codename="turin",
        config={"codename": "turin", "description": "mine"},
        create_if_absent=True,
    )

    draft = repo.get_draft(pid)
    assert draft["codename"] == "turin"
    assert draft["description"] == "mine"


@pytest.mark.contract
def test_a_repository_mints_uuidv7_ids(repo: Any) -> None:
    """Ids the repository generates itself are UUIDv7 — asserted through a real
    backend, on every control plane, rather than by reading the source.

    `tests/unit/test_row_ids.py` proves `new_row_id` returns v7 and that no
    repository calls `uuid4` any more. Neither shows that the two are connected:
    a repository could take the id from its caller, or from a helper the sweep
    missed. This closes that gap, and it is the property the Postgres edition
    depends on — a random primary key inserts at a random B-tree leaf.

    `pid` stays `uuid4()`: it is supplied by the caller here, so it says nothing
    about what the repository mints.
    """
    pid = uuid4()
    repo.save_intent(pid, _config())

    snapshot = repo.create_snapshot(
        pid, _config(), source="api", code_version="abc/0.1.0"
    )

    assert snapshot.id.version == 7, f"snapshot id is v{snapshot.id.version}"
