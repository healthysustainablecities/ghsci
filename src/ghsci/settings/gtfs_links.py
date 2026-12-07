"""A pasted GTFS link and its key.

A link a publisher hands out often carries its key in the query string
(``…/datafeeds?api_key=…&operator_id=RG``). A project keeps the link without it:
the server seals the query in the project's own store
(``ghsci.launch.gtfs_link_keys``) and puts it back on the URL only for the
request that fetches the file, so the key is in no draft, export, snapshot,
stored run or log line. These helpers are the pure half: where a link's query
is, and a configuration without it.

The whole query moves, whatever it holds (a key, or an operator the key's
owner picked): which of its parameters is a secret is the publisher's to say,
not ours to guess. A link without a query is left exactly as typed.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping
from typing import Any, NamedTuple
from urllib.parse import urlsplit, urlunsplit

from ghsci._hashing import tagged_digest


class LinkKey(NamedTuple):
    """One link's query, moved out of its ``fetch`` spec."""

    feed_id: str
    url: str
    """The link as the project keeps it: no query."""
    query: str


def split_link(url: str) -> tuple[str, str | None]:
    """``url`` without its query (and the fragment after it), and the query;
    ``(url, None)`` as typed when there is none."""
    parts = urlsplit(url)
    if not parts.query:
        return url, None
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")), parts.query


def with_query(url: str, query: str | None) -> str:
    """The URL a link is fetched from: the kept link with its query put back."""
    return f"{url}?{query}" if query else url


def link_fetches(config: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """Every pasted link's ``sources.gtfs[i].params.fetch`` (``provider: url``,
    with a ``url`` and a ``feed_id``), in a permissive draft or a full config."""
    sources = config.get("sources")
    entries = sources.get("gtfs") if isinstance(sources, Mapping) else None
    for entry in entries if isinstance(entries, list) else []:
        params = entry.get("params") if isinstance(entry, Mapping) else None
        fetch = params.get("fetch") if isinstance(params, Mapping) else None
        if (
            isinstance(fetch, dict)
            and fetch.get("provider") == "url"
            and isinstance(fetch.get("url"), str)
            and isinstance(fetch.get("feed_id"), str)
        ):
            yield fetch


def without_link_keys(config: dict[str, Any]) -> tuple[dict[str, Any], list[LinkKey]]:
    """``config`` with each link's query moved out, and the queries moved. A copy
    when there was one to move; ``config`` itself, untouched, when there was not."""
    if not any(split_link(f["url"])[1] for f in link_fetches(config)):
        return config, []
    stripped = copy.deepcopy(config)
    moved: list[LinkKey] = []
    for fetch in link_fetches(stripped):
        url, query = split_link(fetch["url"])
        if query is not None:
            fetch["url"] = url
            moved.append(LinkKey(fetch["feed_id"], url, query))
    return stripped, moved


class FeedSource(NamedTuple):
    """How the runner pins one fetched timetable (``GtfsLoader.source_selector``),
    worked out from its ``fetch`` spec alone: no file is read."""

    part: str
    """Its source part: the copy's ``dataset_id`` (which names its feed), else
    the feed id, so two copies of one feed are two parts."""
    selector: str
    """Which feed: provider, feed id and copy or link. Never which bytes."""
    uri: str
    """Where it comes from, for people: a link as kept (no key), else
    ``provider:part``."""
    replaced_in_place: bool
    """Whether its upstream replaces the file at the same address: a link and
    a catalogue's latest copy do; a Mobility Database dataset copy never does."""


def feed_source(fetch: Mapping[str, Any]) -> FeedSource:
    """The pin's names of one ``sources.gtfs[i].params.fetch``. The cache's seed
    of old pins (``backfill_gtfs_pins``) names them as the loader does."""
    provider, feed_id = str(fetch["provider"]), str(fetch["feed_id"])
    dataset_id, url = fetch.get("dataset_id"), fetch.get("url")
    part = str(dataset_id or feed_id)
    return FeedSource(
        part=part,
        selector=tagged_digest("gtfs_feed_v1", provider, feed_id, dataset_id or url),
        uri=str(url) if url else f"{provider}:{part}",
        replaced_in_place=provider == "url" or dataset_id is None,
    )


__all__ = [
    "FeedSource",
    "LinkKey",
    "feed_source",
    "link_fetches",
    "split_link",
    "with_query",
    "without_link_keys",
]
