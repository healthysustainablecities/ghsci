"""The keys of a project's pasted timetable links: kept apart, put back to fetch.

A pasted link's query string often holds its key (``?api_key=…``). The project
keeps the link without it (``settings.gtfs_links``); the query is sealed here,
in the project's store (``ProjectSecretRepository``, the control plane), under
the deployment's link ring (``gtfs.link_secret_keys``). The associated data is
the project, the link's ``feed_id`` and its address, so a key opens only for the
link it came with: copied to another project, or kept under a link pointed
elsewhere, it does not open, and the key never goes to another host.

Every way a key enters goes through :meth:`GtfsLinkKeys.keep` (the draft's save),
:meth:`GtfsLinkKeys.copy` (a duplicated project) or :meth:`GtfsLinkKeys.move_out`
(projects saved before this, at the API's start); every way one leaves is a fetch, through :meth:`GtfsLinkKeys.query`
(the settings page's checks) or :meth:`GtfsLinkKeys.for_run` (a run, which gets
the keys beside its configuration, never in it).

Without a ring nothing can be sealed: a new link with a query string is refused
when it is saved (:class:`LinkKeysNotKept`), and one saved before stays as it
was, named at each start, until a ring is set.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from ghsci.auth.key_ring import KeyRing, KeyRingError
from ghsci.settings.gtfs_links import (
    LinkKey,
    link_fetches,
    split_link,
    without_link_keys,
)
from ghsci.settings.project_config import ProjectConfig
from ghsci.settings.sources import SourceSelection
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import ProjectConfigRepository
from ghsci.storage.interfaces.project_secret import (
    ProjectSecret,
    ProjectSecretRepository,
)

_log = logging.getLogger("ghsci.gtfs.link_keys")

_PREFIX = "gtfs_link/"
_RING_SETTING = "GHSCI_GTFS__LINK_SECRET_KEYS"


class LinkKeysNotKept(ValueError):
    """A new link with a query string, and no ring to seal it with."""


class GtfsLinkKeys:
    """``ring`` and ``store`` are both needed to keep a key; with either missing
    (no ring configured, an app built without a control plane) none is."""

    def __init__(
        self, ring: KeyRing | None, store: ProjectSecretRepository | None
    ) -> None:
        self._ring = ring
        self._store = store

    @property
    def kept(self) -> bool:
        """Whether a link's key can be kept (the settings page asks before adding
        a link with a query string)."""
        return self._ring is not None and self._store is not None

    # --- In ---------------------------------------------------------------------

    def keep(
        self,
        project_id: ProjectId,
        draft: dict[str, Any],
        *,
        stored: Callable[[], Mapping[str, Any] | None],
    ) -> dict[str, Any]:
        """The draft to store: each link's query sealed in the store and the link
        kept without it. ``stored`` reads the draft already stored, needed only
        without a ring: a link saved with its key before is let through as it
        was, so no project is locked out of its own autosave."""
        stripped, moved = without_link_keys(draft)
        if not moved:
            return draft
        if not self.kept:
            before = set(without_link_keys(dict(stored() or {}))[1])
            if any(key not in before for key in moved):
                raise LinkKeysNotKept(
                    f"a link's key cannot be kept without {_RING_SETTING}"
                )
            return draft
        for key in moved:
            self._seal(project_id, key)
        return stripped

    def copy(
        self, source: ProjectId, target: ProjectId, draft: Mapping[str, Any]
    ) -> None:
        """Keep for ``target`` the keys ``source`` keeps for the links in
        ``draft``: a project duplicated with its settings. Each is sealed afresh,
        as a key opens only for the project it is kept for."""
        if not self.kept:
            return
        for fetch in link_fetches(draft):
            url, _ = split_link(fetch["url"])
            query = self.query(source, fetch["feed_id"], url)
            if query:
                self._seal(target, LinkKey(fetch["feed_id"], url, query))

    def forget_removed(self, project_id: ProjectId, draft: Mapping[str, Any]) -> None:
        """Drop the keys of links no longer in the saved ``draft``."""
        if self._store is None:
            return
        present = {_PREFIX + fetch["feed_id"] for fetch in link_fetches(draft)}
        gone = [
            name
            for name in self._store.names(project_id)
            if name.startswith(_PREFIX) and name not in present
        ]
        self._store.delete(project_id, gone)

    def _seal(self, project_id: ProjectId, key: LinkKey) -> None:
        assert self._ring is not None and self._store is not None
        if self.query(project_id, key.feed_id, key.url) == key.query:
            return  # every autosave sends it again
        version, sealed = self._ring.seal(
            key.query.encode(), context=_context(project_id, key.feed_id, key.url)
        )
        self._store.put(
            ProjectSecret(
                project_id=project_id,
                name=_PREFIX + key.feed_id,
                key_version=version,
                ciphertext=sealed,
                updated_at=datetime.now(UTC),
            )
        )

    # --- Out ----------------------------------------------------------------------

    def query(self, project_id: ProjectId, feed_id: str, url: str) -> str | None:
        """The kept query of the link ``feed_id`` at ``url`` (kept without it), or
        ``None``: none was kept, or the one kept is not for this link."""
        if self._ring is None or self._store is None:
            return None
        secret = self._store.get(project_id, _PREFIX + feed_id)
        if secret is None:
            return None
        try:
            return self._ring.open(
                secret.ciphertext,
                key_version=secret.key_version,
                context=_context(project_id, feed_id, url),
            ).decode()
        except KeyRingError as exc:
            _log.warning(
                "the kept key of timetable link %s in project %s does not open "
                "for it (%s); the link is fetched without one",
                feed_id,
                project_id,
                exc,
            )
            return None

    def queries(
        self, project_id: ProjectId, fetches: Iterable[Mapping[str, Any]]
    ) -> dict[str, str]:
        """Each link's query by ``feed_id``, of the ``fetch`` specs given: its own
        when its URL still holds one (saved before, or not saved yet), else the
        one kept for it."""
        found: dict[str, str] = {}
        for fetch in fetches:
            feed_id, link = fetch.get("feed_id"), fetch.get("url")
            if fetch.get("provider") != "url" or not (
                isinstance(feed_id, str) and isinstance(link, str)
            ):
                continue
            url, query = split_link(link)
            query = query or self.query(project_id, feed_id, url)
            if query:
                found.setdefault(feed_id, query)
        return found

    def for_run(
        self, project_id: ProjectId, config: ProjectConfig
    ) -> tuple[ProjectConfig, dict[str, str]]:
        """``config`` with no link key in it (what a run freezes as its snapshot,
        hands to the worker and resolves), and the keys on their own (what its
        fetches need). A config that holds none is returned as it is."""
        entries = config.sources.gtfs
        queries = self.queries(
            project_id, (entry.params.get("fetch") or {} for entry in entries)
        )
        kept = [_without_key(entry) for entry in entries]
        if all(new is old for new, old in zip(kept, entries, strict=True)):
            return config, queries
        sources = config.sources.model_copy(update={"gtfs": kept})
        return config.model_copy(update={"sources": sources}), queries

    # --- At the start -------------------------------------------------------------

    def move_out(
        self, projects: ProjectConfigRepository, *copies: ProjectConfigRepository
    ) -> int:
        """At the API's start: move the key of each link saved with one (before
        this change) out of the drafts of ``projects``, sealing it, and out of the
        drafts' ``copies`` (the control plane's, made by a workflow: older, so
        only stripped); re-seal every kept key under the ring's first key; drop
        the keys of projects that are gone. Idempotent: a second start rewrites
        nothing. Returns how many drafts were rewritten."""
        rewritten = 0
        known: set[ProjectId] = set()
        links: dict[tuple[ProjectId, str], bytes] = {}
        for repo in (projects, *copies):
            for record in repo.list_projects():
                draft = dict(repo.get_draft(record.id) or {})
                stripped, keys = without_link_keys(draft)
                if repo is projects:
                    known.add(record.id)
                    for fetch in link_fetches(stripped):
                        links[(record.id, _PREFIX + fetch["feed_id"])] = _context(
                            record.id, fetch["feed_id"], fetch["url"]
                        )
                if not keys:
                    continue
                if not self.kept:
                    if repo is projects:
                        _log.warning(
                            "project %s keeps %d timetable link key(s) in its "
                            "configuration; set %s to move them out of it",
                            record.id,
                            len(keys),
                            _RING_SETTING,
                        )
                    continue
                if repo is projects:
                    for key in keys:
                        self._seal(record.id, key)
                repo.save_draft(
                    record.id,
                    name=record.name,
                    codename=record.codename,
                    config=stripped,
                )
                rewritten += 1
        if self._store is None:
            return rewritten
        for secret in self._store.list_all():
            if secret.project_id not in known:
                self._store.delete_for_project(secret.project_id)
            elif (
                self._ring is not None
                and secret.key_version != self._ring.active_version
                and (secret.project_id, secret.name) in links
            ):
                self._reseal(secret, links[(secret.project_id, secret.name)])
        return rewritten

    def _reseal(self, secret: ProjectSecret, context: bytes) -> None:
        """``secret`` sealed again under the ring's first key, so the key it was
        sealed under can leave the ring."""
        assert self._ring is not None and self._store is not None
        try:
            plain = self._ring.open(
                secret.ciphertext, key_version=secret.key_version, context=context
            )
        except KeyRingError as exc:
            _log.warning(
                "%s of project %s does not open (%s); left as it is",
                secret.name,
                secret.project_id,
                exc,
            )
            return
        version, sealed = self._ring.seal(plain, context=context)
        self._store.put(
            secret.model_copy(
                update={
                    "key_version": version,
                    "ciphertext": sealed,
                    "updated_at": datetime.now(UTC),
                }
            )
        )


def _without_key(entry: SourceSelection) -> SourceSelection:
    fetch = entry.params.get("fetch") or {}
    link = fetch.get("url") if fetch.get("provider") == "url" else None
    if not isinstance(link, str) or split_link(link)[1] is None:
        return entry
    params = {**entry.params, "fetch": {**fetch, "url": split_link(link)[0]}}
    return entry.model_copy(update={"params": params})


def _context(project_id: ProjectId, feed_id: str, url: str) -> bytes:
    return b"ghsci-gtfs-link\x00" + f"{project_id}\x00{feed_id}\x00{url}".encode()


__all__ = ["GtfsLinkKeys", "LinkKeysNotKept"]
