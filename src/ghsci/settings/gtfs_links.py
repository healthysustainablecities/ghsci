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


__all__ = ["LinkKey", "link_fetches", "split_link", "with_query", "without_link_keys"]
