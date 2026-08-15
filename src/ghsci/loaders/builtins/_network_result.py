"""Loader-result entry points over the spatial network artifact.

The graph rebuild itself lives in ``ghsci.spatial.network_io`` (neutral spatial
core — also consumed by the accessibility indicators, and hashed into their
code-identity term). These wrappers adapt the **loaders'** shape — an upstream
``LoaderRunResult`` carrying the ``network`` sentinel feature — and stay on the
loaders side so the spatial core never imports loader types.
"""

from __future__ import annotations

from typing import Any

from ghsci.loaders.result import LoaderRunResult
from ghsci.spatial.network_io import (
    NetworkTables,
    graph_from_sentinel_attrs,
    network_tables_from_sentinel_attrs,
    require_target_crs,
)


def _sentinel(network_result: LoaderRunResult, *, purpose: str) -> Any:
    """The upstream ``network`` sentinel feature, or raise a ``ValueError``
    naming what the caller needed it for. Shared by every sentinel consumer
    in this module so the lookup + error text live in one place."""
    feats = network_result.applied.get("features", [])
    sentinel = next((f for f in feats if f.type_slug == "network"), None)
    if sentinel is None:
        raise ValueError(
            f"upstream 'network' loader produced no sentinel feature; cannot {purpose}."
        )
    return sentinel


def read_network_target_crs(network_result: LoaderRunResult) -> str:
    """Read the network's metric ``target_crs`` from the upstream ``network``
    sentinel's ``attributes_json`` — without deserialising the GeoParquet or
    rebuilding the graph. Use this when only the CRS is needed (e.g. the
    ``grid`` origin model reprojects grid-cell centroids into the network's
    metric space but never walks edges). Raises if the sentinel or its
    ``target_crs`` is missing."""
    sentinel = _sentinel(network_result, purpose="read the network CRS")
    return require_target_crs(sentinel.attributes_json)


def load_network_graph(network_result: LoaderRunResult) -> Any:
    """Rebuild the osmnx graph from the upstream ``network`` sentinel's
    GeoParquet nodes+edges (loader-result entry point — SamplePointLoader's
    legacy walk). Raises if the sentinel, its ``target_crs``, or either file
    is missing."""
    sentinel = _sentinel(network_result, purpose="load the routing graph")
    return graph_from_sentinel_attrs(sentinel.attributes_json)


def load_network_tables(network_result: LoaderRunResult) -> NetworkTables:
    """Load the canonical node/edge tables without constructing NetworkX."""
    sentinel = _sentinel(network_result, purpose="load the network tables")
    return network_tables_from_sentinel_attrs(sentinel.attributes_json)
