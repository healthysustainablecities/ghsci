"""Tier 3 — ``ProjectConfigRepository`` contract test.

Runs against the SQLite control plane, the only implementation: the plane owns
projects, drafts and snapshots in both editions (ADR 0026).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci._hashing import canonical_digest
from ghsci.settings import (
    CountryReference,
    CRSReference,
    ProjectConfig,
    RegionFromPlace,
)
from ghsci.storage.errors import (
    DraftChangedError,
    NotFoundError,
    PreconditionFailedError,
)
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    UnknownProjectError,
    UnknownSnapshotError,
)
from ghsci.testing import make_population_source, make_project_config
from tests._support.control_plane import control_plane, seed_project


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Any]:
    with control_plane("sqlite", tmp_path) as backend:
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
def test_seeded_project_then_create_snapshot(repo: Any) -> None:
    pid = uuid4()
    record = seed_project(repo, pid, _config())
    assert record.id == pid
    assert record.codename == "atlas"

    snapshot = repo.create_snapshot(
        pid, _config(), source="api", code_version="abc/0.1.0"
    )
    assert snapshot.project_id == pid
    assert snapshot.config_version == 1
    assert snapshot.config_hash
    assert snapshot.source == "api"
    # ``test_row_ids.py`` proves ``new_row_id`` mints UUIDv7; this, that the
    # repository uses it.
    assert snapshot.id.version == 7

    again = repo.create_snapshot(pid, _config(), source="api", code_version="abc/0.1.0")
    assert (again.id, again.config_version) == (snapshot.id, 1)


@pytest.mark.contract
def test_distinct_configs_produce_distinct_snapshots(repo: Any) -> None:
    pid = uuid4()
    seed_project(repo, pid, _config())
    a = repo.create_snapshot(pid, _config(), source="api", code_version="abc/0.1.0")
    cfg2 = _config()
    cfg2 = cfg2.model_copy(update={"target_year": 2025})
    b = repo.create_snapshot(pid, cfg2, source="api", code_version="abc/0.1.0")
    assert a.id != b.id
    assert a.config_hash != b.config_hash
    assert b.config_version == a.config_version + 1
    assert [s.id for s in repo.list_snapshots(pid)] == [b.id, a.id]  # newest first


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
    seed_project(repo, pid, _config())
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
@pytest.mark.parametrize("create_if_absent", [True, False])
def test_save_draft_overwrites_and_syncs_identity(
    repo: Any, create_if_absent: bool
) -> None:
    """``False`` is the autosave path: refusing unknown ids must not start
    refusing ordinary edits."""
    pid = uuid4()
    draft = _partial_draft()
    record = repo.save_draft(
        pid, name="Atlas", codename="atlas", config=draft, create_if_absent=True
    )
    assert (record.id, record.codename) == (pid, "atlas")
    # A partial config persists verbatim, its uncontested codename included.
    assert repo.get_draft(pid) == draft

    updated = {"name": "Atlas 2", "codename": "atlas2", "target_year": 2030}
    record = repo.save_draft(
        pid,
        name="Atlas 2",
        codename="atlas2",
        config=updated,
        create_if_absent=create_if_absent,
    )
    assert record.id == pid
    assert repo.get_draft(pid) == updated
    record = repo.get_project(pid)
    assert (record.name, record.codename) == ("Atlas 2", "atlas2")


@pytest.mark.contract
def test_save_draft_refuses_to_replace_a_draft_its_sender_has_not_seen(
    repo: Any,
) -> None:
    pid = uuid4()

    def save(config: dict[str, Any], replaces: str | None) -> None:
        repo.save_draft(
            pid,
            name="Atlas",
            codename="atlas",
            config=config,
            create_if_absent=True,
            replaces=replaces,
        )

    read = _partial_draft()
    save(read, None)
    first = {**read, "target_year": 2030}
    save(first, canonical_digest(read))
    with pytest.raises(DraftChangedError):
        save({**read, "description": "from the other tab"}, canonical_digest(read))
    assert repo.get_draft(pid) == first
    # A retry of the save whose answer was lost is not a conflict with itself.
    save(first, canonical_digest(read))
    # No version named: replaces whatever is stored.
    save(read, None)
    assert repo.get_draft(pid) == read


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
    """Several BRAND-NEW projects sharing a default codename must all save: the
    UNIQUE column would otherwise 500 the second one's first autosave.

    The draft must carry the suffixed codename too. Apply refuses a config whose
    codename is not the stored row's, so a draft left saying ``untitled-project``
    failed on EVERY run, naming a codename the user never chose.
    """
    wanted = ["untitled-project", "untitled-project_2", "untitled-project_3"]
    pids = [uuid4() for _ in wanted]
    records = [
        repo.save_draft(
            pid,
            name="A",
            codename="untitled-project",
            config={"codename": "untitled-project"},
            create_if_absent=True,
        )
        for pid in pids
    ]

    assert [r.codename for r in records] == wanted
    assert [repo.get_project(p).codename for p in pids] == wanted
    assert [repo.get_draft(p)["codename"] for p in pids] == wanted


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
def test_delete_project_removes_project_and_snapshots(repo: Any) -> None:
    pid = uuid4()
    seed_project(repo, pid, _config("reuse-me"))
    snap = repo.create_snapshot(
        pid, _config("reuse-me"), source="api", code_version="v1"
    )

    assert repo.delete_project_if_present(pid) is True

    with pytest.raises(UnknownProjectError):
        repo.get_project(pid)
    with pytest.raises(UnknownSnapshotError):
        repo.get_snapshot(snap.id)
    assert repo.list_snapshots(pid) == []
    assert repo.delete_project_if_present(pid) is False
    # The delete-then-autosave race: a save without create intent must not
    # resurrect the row.
    with pytest.raises(NotFoundError):
        repo.save_draft(
            pid, name="Atlas", codename="reuse-me", config={"target_year": 2032}
        )
    assert pid not in {r.id for r in repo.list_projects()}
    # The codename is free again.
    reused = repo.save_draft(
        uuid4(), name="A2", codename="reuse-me", config={}, create_if_absent=True
    )
    assert reused.codename == "reuse-me"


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


def _rerun(
    repo: Any,
    source: Any,
    owner: str,
    snapshot: str = "s1",
    comparison: str | None = None,
) -> Any:
    pid = uuid4()
    codename = f"rerun-{pid.hex}"
    repo.create_rerun(
        pid,
        name="Atlas",
        codename=codename,
        config={"codename": codename},
        owner_id=owner,
        source_id=source,
        snapshot_id=snapshot,
        comparison=comparison,
    )
    return pid


@pytest.mark.contract
def test_a_snapshots_rerun_is_hidden_from_every_list_and_still_runs(repo: Any) -> None:
    source, owner = uuid4(), str(uuid4())
    repo.save_draft(
        source,
        name="Atlas",
        codename="atlas",
        config={"codename": "atlas"},
        create_if_absent=True,
        owner_id=owner,
    )
    hidden = _rerun(repo, source, owner)

    assert [p.id for p in repo.list_projects()] == [source]
    assert [p.id for p in repo.list_projects_for_owner(owner)] == [source]
    # An account's deletion and the timetable keys have to see it.
    for everything in (
        repo.list_projects(visible=False),
        repo.list_projects_for_owner(owner, visible=False),
    ):
        assert {p.id for p in everything} == {source, hidden}
    assert repo.get_project(hidden).owner_id == owner
    assert repo.get_draft(hidden) == {"codename": f"rerun-{hidden.hex}"}
    (found,) = repo.list_reruns()
    assert (found.project.id, found.source_id, found.snapshot_id) == (
        hidden,
        source,
        "s1",
    )


@pytest.mark.contract
def test_one_snapshot_of_a_project_is_run_again_at_a_time(repo: Any) -> None:
    source, owner = uuid4(), str(uuid4())
    hidden = _rerun(repo, source, owner)
    with pytest.raises(ProjectInUseError):
        _rerun(repo, source, owner, "s2")
    assert [r.project.id for r in repo.list_reruns()] == [hidden]
    _rerun(repo, uuid4(), owner)  # another project's is its own affair


@pytest.mark.contract
def test_only_the_two_runs_of_one_comparison_are_under_way_together(repo: Any) -> None:
    source, owner = uuid4(), str(uuid4())
    repo.save_draft(
        source,
        name="Atlas",
        codename="atlas",
        config={"codename": "atlas"},
        create_if_absent=True,
        owner_id=owner,
    )
    _rerun(repo, source, owner, "s1", "s1_s2")
    for snapshot, comparison in (
        ("s1", "s1_s2"),  # that run again
        ("s2", None),
        ("s2", "s2_s3"),
    ):
        with pytest.raises(ProjectInUseError):
            _rerun(repo, source, owner, snapshot, comparison)

    _rerun(repo, source, owner, "s2", "s1_s2")

    assert sorted((r.snapshot_id, r.comparison) for r in repo.list_reruns()) == [
        ("s1", "s1_s2"),
        ("s2", "s1_s2"),
    ]
