"""Tier 2 — a pasted timetable link's key (plan GTFS-5).

A link a publisher hands out often carries its key in the query string
(``?api_key=…``). The project used to keep it as typed, so the key reached the
draft, every export and every stored run. Now the project keeps the link without
its query; the query is sealed in the project's own store (AES-256-GCM, bound to
the project, the link and the key version) and put back on the URL only by the
request that fetches the file.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.auth.key_ring import KeyRing, KeyRingError
from ghsci.launch.gtfs_link_keys import GtfsLinkKeys, LinkKeysNotKept
from ghsci.settings.gtfs_links import split_link, with_query, without_link_keys
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane

pytestmark = pytest.mark.unit

_KEYED = "https://api.511.example/transit/datafeeds?api_key=s3cr3t-k3y&operator_id=RG"
_KEPT = "https://api.511.example/transit/datafeeds"
_QUERY = "api_key=s3cr3t-k3y&operator_id=RG"


def _key(version: str, byte: bytes) -> str:
    return f"{version}:{base64.urlsafe_b64encode(byte * 32).decode()}"


_RING_V1 = _key("v1", b"a")
_RING_V2 = f"{_key('v2', b'b')},{_RING_V1}"


def _entry(fetch: dict[str, Any]) -> dict[str, Any]:
    return {
        "loader": "gtfs_loader",
        "preset": None,
        "params": {"fetch": fetch},
        "metadata": {
            "title": "Bay",
            "attribution": "Bay",
            "license": "Unknown",
            "citations": [_KEPT],
        },
    }


def _draft(*fetches: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": "Bay",
        "codename": "bay",
        "sources": {"gtfs": [_entry(f) for f in fetches]},
    }


def _link(feed_id: str = "link-1", url: str = _KEYED, **more: Any) -> dict[str, Any]:
    return {"provider": "url", "feed_id": feed_id, "url": url, **more}


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    yield plane
    plane.close()


def _keys(plane: SqliteControlPlane, ring: str | None = _RING_V1) -> GtfsLinkKeys:
    return GtfsLinkKeys(
        KeyRing(ring, name="GHSCI_GTFS__LINK_SECRET_KEYS") if ring else None,
        plane.project_secret,
    )


def _project(plane: SqliteControlPlane, draft: dict[str, Any]) -> ProjectId:
    """A project whose stored draft is ``draft``, as one saved before this change."""
    pid = ProjectId(uuid4())
    plane.project_config.save_draft(
        pid,
        name="Bay",
        codename=f"bay-{pid.hex[:6]}",
        config=draft,
        create_if_absent=True,
    )
    return pid


# --- The link and its query -----------------------------------------------------


@pytest.mark.parametrize(
    ("url", "kept", "query"),
    [
        (_KEYED, _KEPT, _QUERY),
        ("https://feeds.example/g.zip", "https://feeds.example/g.zip", None),
        # Nothing after the "?": nothing to keep apart, and the link as typed.
        ("https://feeds.example/g.zip?", "https://feeds.example/g.zip?", None),
        ("https://feeds.example/g.zip#top", "https://feeds.example/g.zip#top", None),
        (
            "https://Feeds.example:443/a%20b.zip?k=v#x",
            "https://Feeds.example:443/a%20b.zip",
            "k=v",
        ),
    ],
)
def test_a_link_keeps_its_address_and_gives_up_its_query(
    url: str, kept: str, query: str | None
) -> None:
    assert split_link(url) == (kept, query)
    if query is not None:
        assert with_query(kept, query) == f"{kept}?{query}"
    assert with_query(kept, None) == kept


def test_a_config_without_a_link_key_is_left_as_it_is() -> None:
    draft = _draft(
        _link(url="https://feeds.example/g.zip"),
        {"provider": "mobilitydatabase", "feed_id": "mdb-1"},
    )
    stripped, moved = without_link_keys(draft)
    assert stripped == draft and moved == []


def test_each_link_query_is_moved_out_of_a_copy() -> None:
    draft = _draft(_link(), _link("link-2", "https://feeds.example/g.zip"))
    before = json.dumps(draft)
    stripped, moved = without_link_keys(draft)
    assert json.dumps(draft) == before  # the input is not touched
    assert [e["params"]["fetch"]["url"] for e in stripped["sources"]["gtfs"]] == [
        _KEPT,
        "https://feeds.example/g.zip",
    ]
    assert [(k.feed_id, k.url, k.query) for k in moved] == [("link-1", _KEPT, _QUERY)]
    assert "s3cr3t" not in json.dumps(stripped)


def test_a_malformed_draft_is_passed_through() -> None:
    for draft in (
        {},
        {"sources": None},
        {"sources": {"gtfs": "x"}},
        {"sources": {"gtfs": [None, {"params": {"fetch": "x"}}]}},
    ):
        assert without_link_keys(draft) == (draft, [])


# --- The key ring ---------------------------------------------------------------


def test_a_sealed_key_opens_only_in_its_own_context() -> None:
    ring = KeyRing(_RING_V1, name="RING")
    version, sealed = ring.seal(b"k=v", context=b"project-a")
    assert version == "v1" and b"k=v" not in sealed
    assert ring.open(sealed, key_version=version, context=b"project-a") == b"k=v"
    with pytest.raises(KeyRingError):
        ring.open(sealed, key_version=version, context=b"project-b")
    with pytest.raises(KeyRingError):
        ring.open(
            sealed[:-1] + bytes([sealed[-1] ^ 1]),
            key_version=version,
            context=b"project-a",
        )


def test_the_first_key_seals_and_every_key_opens() -> None:
    old = KeyRing(_RING_V1, name="RING")
    version, sealed = old.seal(b"k=v", context=b"c")
    rotated = KeyRing(_RING_V2, name="RING")
    assert rotated.active_version == "v2"
    assert rotated.open(sealed, key_version=version, context=b"c") == b"k=v"
    # The version is bound too: a v1 ciphertext does not open as v2.
    with pytest.raises(KeyRingError):
        rotated.open(sealed, key_version="v2", context=b"c")
    with pytest.raises(KeyRingError, match="v9"):
        rotated.open(sealed, key_version="v9", context=b"c")


@pytest.mark.parametrize(
    "ring", ["", "v1", "v1:", "v1:not-base64!", _key("v1", b"a")[:-8]]
)
def test_a_ring_that_cannot_be_read_is_refused_by_name(ring: str) -> None:
    with pytest.raises(KeyRingError, match="RING_NAME"):
        KeyRing(ring, name="RING_NAME")


# --- Saving a project -----------------------------------------------------------


def test_a_saved_link_keeps_no_key_and_the_store_holds_it_sealed(
    plane: SqliteControlPlane,
) -> None:
    keys = _keys(plane)
    pid = _project(plane, _draft())
    stored = keys.keep(pid, _draft(_link()), stored=lambda: None)
    assert stored["sources"]["gtfs"][0]["params"]["fetch"]["url"] == _KEPT
    assert "s3cr3t" not in json.dumps(stored)
    [secret] = plane.project_secret.list_all()
    assert secret.project_id == pid and b"s3cr3t" not in secret.ciphertext
    assert keys.query(pid, "link-1", _KEPT) == _QUERY


def test_a_key_opens_only_for_its_project_and_its_link(
    plane: SqliteControlPlane,
) -> None:
    keys = _keys(plane)
    pid, other = _project(plane, _draft()), _project(plane, _draft())
    keys.keep(pid, _draft(_link()), stored=lambda: None)
    [secret] = plane.project_secret.list_all()
    # The row copied into another project (a restored backup, a hand edit).
    plane.project_secret.put(secret.model_copy(update={"project_id": other}))
    assert keys.query(other, "link-1", _KEPT) is None
    # The same name under another address: the key never goes to another host.
    assert (
        keys.query(pid, "link-1", "https://attacker.example/transit/datafeeds") is None
    )


def test_saving_again_keeps_the_key_and_removing_the_link_forgets_it(
    plane: SqliteControlPlane,
) -> None:
    keys = _keys(plane)
    pid = _project(plane, _draft())
    first = keys.keep(pid, _draft(_link()), stored=lambda: None)
    # The page saves the link again as it now reads it (no query): kept.
    again = keys.keep(pid, first, stored=lambda: first)
    keys.forget_removed(pid, again)
    assert keys.query(pid, "link-1", _KEPT) == _QUERY
    keys.forget_removed(pid, _draft())
    assert plane.project_secret.list_all() == []


def test_without_a_ring_a_new_link_key_is_refused(plane: SqliteControlPlane) -> None:
    keys = _keys(plane, ring=None)
    assert not keys.kept
    pid = _project(plane, _draft())
    with pytest.raises(LinkKeysNotKept):
        keys.keep(pid, _draft(_link()), stored=lambda: _draft())
    # A link without one is saved as before.
    plain = _draft(_link(url="https://feeds.example/g.zip"))
    assert keys.keep(pid, plain, stored=lambda: None) == plain


def test_without_a_ring_a_link_saved_with_its_key_before_is_left_as_it_was(
    plane: SqliteControlPlane,
) -> None:
    """No project is locked out of its own autosave, and no key is lost: the link
    stays as it was until the server has a ring to move its key into."""
    keys = _keys(plane, ring=None)
    before = _draft(_link())
    pid = _project(plane, before)
    edited = {**before, "target_year": 2024}
    assert keys.keep(pid, edited, stored=lambda: before) == edited
    with pytest.raises(LinkKeysNotKept):
        keys.keep(pid, _draft(_link(url=_KEYED + "x")), stored=lambda: before)


# --- At run time ----------------------------------------------------------------


def test_a_run_gets_the_link_without_its_key_and_the_key_on_its_own(
    plane: SqliteControlPlane,
) -> None:
    from ghsci.settings import ProjectConfig

    keys = _keys(plane)
    pid = _project(plane, _draft())
    saved = keys.keep(pid, _draft(_link()), stored=lambda: None)
    # A snapshot pinned before this change still has its key in the URL.
    legacy = _link("link-2", "https://other.example/g.zip?token=t0k3n")
    config = ProjectConfig.model_validate(
        _minimal_config([*saved["sources"]["gtfs"], _entry(legacy)])
    )
    run_config, queries = keys.for_run(pid, config)
    assert queries == {"link-1": _QUERY, "link-2": "token=t0k3n"}
    dumped = run_config.model_dump_json()
    assert "s3cr3t" not in dumped and "t0k3n" not in dumped
    # A config with no key at all is the very same object.
    plain = ProjectConfig.model_validate(_minimal_config([]))
    assert keys.for_run(pid, plain) == (plain, {})


def _minimal_config(gtfs: list[dict[str, Any]]) -> dict[str, Any]:
    from ghsci.testing import make_project_config

    data = json.loads(make_project_config().model_dump_json(by_alias=True))
    data["sources"]["gtfs"] = gtfs
    return data


# --- Projects saved before this change ------------------------------------------


def test_keys_saved_before_are_moved_out_once(plane: SqliteControlPlane) -> None:
    keys = _keys(plane)
    pid = _project(plane, _draft(_link()))
    untouched = _project(plane, _draft(_link("link-9", "https://feeds.example/g.zip")))
    plain_before = plane.project_config.get_draft(untouched)
    assert keys.move_out(plane.project_config) == 1
    stored = plane.project_config.get_draft(pid)
    assert stored is not None and "s3cr3t" not in json.dumps(stored)
    assert keys.query(pid, "link-1", _KEPT) == _QUERY
    assert plane.project_config.get_draft(untouched) == plain_before
    # Idempotent: nothing left to move, nothing rewritten.
    assert keys.move_out(plane.project_config) == 0
    assert keys.query(pid, "link-1", _KEPT) == _QUERY


def test_without_a_ring_keys_saved_before_stay_and_are_named(
    plane: SqliteControlPlane, caplog: pytest.LogCaptureFixture
) -> None:
    pid = _project(plane, _draft(_link()))
    with caplog.at_level(logging.WARNING):
        assert _keys(plane, ring=None).move_out(plane.project_config) == 0
    stored = plane.project_config.get_draft(pid)
    assert stored is not None
    assert stored["sources"]["gtfs"][0]["params"]["fetch"]["url"] == _KEYED  # type: ignore[index]
    assert str(pid) in caplog.text and "GHSCI_GTFS__LINK_SECRET_KEYS" in caplog.text
    assert "s3cr3t" not in caplog.text


def test_a_new_ring_key_reseals_every_link_key_at_start(
    plane: SqliteControlPlane,
) -> None:
    pid = _project(plane, _draft())
    saved = _keys(plane, _RING_V1).keep(pid, _draft(_link()), stored=lambda: None)
    plane.project_config.save_draft(pid, name="Bay", codename="bay", config=saved)
    rotated = _keys(plane, _RING_V2)
    rotated.move_out(plane.project_config)
    [secret] = plane.project_secret.list_all()
    assert secret.key_version == "v2"
    # The retired key is no longer needed.
    assert _keys(plane, _key("v2", b"b")).query(pid, "link-1", _KEPT) == _QUERY


def test_a_project_being_deleted_has_its_keys_resealed_too(
    plane: SqliteControlPlane,
) -> None:
    """Hidden while its deletion is active (spec D4), but a deletion that
    fails shows it again: a key left under the retired ring key would then be
    unreadable."""

    from datetime import UTC, datetime

    from ghsci.storage.interfaces.deletion import ProjectDeletionOperation

    pid = _project(plane, _draft())
    saved = _keys(plane, _RING_V1).keep(pid, _draft(_link()), stored=lambda: None)
    plane.project_config.save_draft(pid, name="Bay", codename="bay", config=saved)
    now = datetime.now(UTC)
    plane.project_deletion.start_deletion(
        ProjectDeletionOperation(
            id=str(uuid4()),
            project_id=str(pid),
            idempotency_key=f"project-deletion:{pid}",
            requested_by=None,
            created_at=now,
            updated_at=now,
        )
    )

    _keys(plane, _RING_V2).move_out(plane.project_config)

    [secret] = plane.project_secret.list_all()
    assert secret.key_version == "v2"


def test_the_keys_of_a_project_that_is_gone_are_removed_at_start(
    plane: SqliteControlPlane,
) -> None:
    keys = _keys(plane)
    pid = _project(plane, _draft())
    keys.keep(pid, _draft(_link()), stored=lambda: None)
    keys.keep(ProjectId(uuid4()), _draft(_link()), stored=lambda: None)
    keys.move_out(plane.project_config)
    assert [s.project_id for s in plane.project_secret.list_all()] == [pid]


def test_a_deleted_project_takes_its_keys_with_it(plane: SqliteControlPlane) -> None:
    keys = _keys(plane)
    pid = _project(plane, _draft())
    keys.keep(pid, _draft(_link()), stored=lambda: None)
    plane.delete_project_records(str(pid))
    assert plane.project_secret.list_all() == []


def test_a_factory_reset_removes_every_link_key(plane: SqliteControlPlane) -> None:
    keys = _keys(plane)
    keys.keep(_project(plane, _draft()), _draft(_link()), stored=lambda: None)
    plane.purge_global_state()
    assert plane.project_secret.list_all() == []


# --- Exports --------------------------------------------------------------------


def test_an_exported_snapshot_has_no_link_key() -> None:
    from ghsci.settings.serialization import project_config_json_to_yaml

    exported = project_config_json_to_yaml(json.dumps(_draft(_link())))
    assert "s3cr3t" not in exported and _KEPT in exported


def test_the_link_ring_is_masked_in_every_dump() -> None:
    from ghsci.settings import DeploymentConfig

    config = DeploymentConfig.model_validate({"gtfs": {"link_secret_keys": _RING_V1}})
    secret = _RING_V1.split(":", 1)[1]
    assert secret not in config.model_dump_json()
    assert secret not in config.model_dump_json(context={"reveal_secrets": True})
    assert secret not in repr(config)
    assert config.gtfs.link_secret_key_ring() == _RING_V1
    assert DeploymentConfig().gtfs.link_secret_key_ring() is None


# --- A duplicated project -------------------------------------------------------


def test_a_copy_keeps_the_keys_of_the_links_it_was_copied_with(
    plane: SqliteControlPlane,
) -> None:
    keys = _keys(plane)
    source = ProjectId(uuid4())
    stored = keys.keep(source, _draft(_link()), stored=lambda: None)
    copy = ProjectId(uuid4())

    keys.copy(source, copy, stored)

    assert keys.query(copy, "link-1", _KEPT) == _QUERY
    assert keys.query(source, "link-1", _KEPT) == _QUERY  # the original keeps its own


def test_a_copy_gets_no_key_where_none_can_be_kept(plane: SqliteControlPlane) -> None:
    source = ProjectId(uuid4())
    stored = _keys(plane).keep(source, _draft(_link()), stored=lambda: None)
    copy = ProjectId(uuid4())

    _keys(plane, ring=None).copy(source, copy, stored)

    assert plane.project_secret.names(copy) == []
