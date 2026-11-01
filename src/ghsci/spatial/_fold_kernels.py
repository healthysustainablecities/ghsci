"""Compiled kernel of the legacy fold's simplification: OSMnx's ``_build_path``.

Imported lazily by ``columnar_fold.simplify``, so importing the engine compiles
nothing. Module-level functions, so numba's disk cache holds.

OSMnx builds one path for every (endpoint, successor that is not an endpoint) pair:
it starts at the endpoint, goes through that successor, and follows the one
successor not yet in the path until it reaches another endpoint. The paths do not
read each other (the graph is not changed until all are built), so they can be
walked in any order. The walk is the only inherently sequential part of the
simplification; everything around it is array work.
"""

from __future__ import annotations

import numpy as np
from numba import njit


@njit(cache=True, nogil=True)
def _position(indptr: np.ndarray, succ: np.ndarray, u: int, v: int) -> int:
    """Where ``v`` stands in ``u``'s successors, or -1."""
    for q in range(indptr[u], indptr[u + 1]):
        if succ[q] == v:
            return q
    return -1


@njit(cache=True, nogil=True)
def walk_paths(
    indptr: np.ndarray,
    succ: np.ndarray,
    first_arc: np.ndarray,
    arc_length: np.ndarray,
    is_endpoint: np.ndarray,
    cand_endpoint: np.ndarray,
    cand_successor: np.ndarray,
    mark: np.ndarray,
    fill: bool,
    ptr: np.ndarray,
    lens: np.ndarray,
    nodes: np.ndarray,
    hop_arc: np.ndarray,
    path_length: np.ndarray,
) -> int:
    """OSMnx ``_build_path`` for every candidate (endpoint, successor) pair.

    The graph is a CSR of distinct successors in the order the multigraph lists them
    (``indptr``, ``succ``); ``first_arc[q]`` is the arc with key 0 on that pair, the
    one OSMnx reads the attributes of. A first pass (``fill`` False) only measures
    each path into ``lens``; a second writes the nodes of path ``c`` to
    ``nodes[ptr[c]:ptr[c + 1]]``, the arc of each hop to ``hop_arc``, and the sum of
    the hops' lengths, added in order as plain float64 (OSMnx sums ``np.float64``
    values; Python's compensated ``sum`` applies to floats only), to ``path_length``.

    Returns -1, or the node at which OSMnx would raise "Impossible simplify
    pattern" (a node that is not an endpoint with several unvisited successors).
    """
    stamp = 0
    for c in range(cand_endpoint.shape[0]):
        endpoint = cand_endpoint[c]
        successor = cand_successor[c]
        stamp += 1
        mark[endpoint] = stamp
        mark[successor] = stamp
        n = 2
        if fill:
            base = ptr[c]
            nodes[base] = endpoint
            nodes[base + 1] = successor
        # the first successor of ``successor`` that is not already in the path (OSMnx
        # returns after that one; a node with only two neighbours has no other to try)
        for q in range(indptr[successor], indptr[successor + 1]):
            first = succ[q]
            if mark[first] == stamp:
                continue
            mark[first] = stamp
            if fill:
                nodes[ptr[c] + n] = first
            n += 1
            here = first
            while not is_endpoint[here]:
                nxt = -1
                unvisited = 0
                for q2 in range(indptr[here], indptr[here + 1]):
                    candidate = succ[q2]
                    if mark[candidate] != stamp:
                        unvisited += 1
                        if unvisited == 1:
                            nxt = candidate
                if unvisited == 1:
                    mark[nxt] = stamp
                    if fill:
                        nodes[ptr[c] + n] = nxt
                    n += 1
                    here = nxt
                elif unvisited == 0:
                    # a self-looping way closes on the endpoint; otherwise a
                    # digitisation quirk ends the path where it stands
                    if _position(indptr, succ, here, endpoint) >= 0:
                        if fill:
                            nodes[ptr[c] + n] = endpoint
                        n += 1
                    break
                else:
                    return int(here)
            break
        lens[c] = n
        if fill:
            total = 0.0
            hop0 = ptr[c] - c
            for i in range(n - 1):
                p = _position(indptr, succ, nodes[ptr[c] + i], nodes[ptr[c] + i + 1])
                arc = first_arc[p]
                hop_arc[hop0 + i] = arc
                total += arc_length[arc]
            path_length[c] = total
    return -1
