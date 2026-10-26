"""Compiled kernel of legacy's nearest-destination search (``legacy_v4_16``).

Imported lazily by ``_leg_capped_distances``, so importing ``_accessibility_core``
compiles nothing. Module-level functions, so numba's disk cache holds.
"""

from __future__ import annotations

import numpy as np
from numba import njit


@njit(cache=True, nogil=True)
def leg_capped_min_chunk(
    indptr: np.ndarray,
    indices: np.ndarray,
    weights: np.ndarray,
    seeds: np.ndarray,
    offsets: np.ndarray,
    cap: float,
    out: np.ndarray,
) -> None:
    """Dijkstra from each seed on its own, bounded at ``cap``, folded into ``out``.

    Every node ``v`` that seed ``si`` settles is within ``cap`` of it (inclusive),
    and takes ``out[v] = min(out[v], distance + offsets[si])``; nothing else is
    written. A minimum does not depend on the order it is taken in, so seeds can
    be chunked and the chunks' ``out`` folded together in any order.

    The values are scipy's ``dijkstra(..., limit=...)`` bit for bit. A distance is
    the sum of the weights along the path from the seed, added one at a time in
    that order in float64 (``best_d + weights[k]``, as scipy's ``v.val +
    csr_weights[j]``), and Dijkstra's answer is the smallest such sum over the
    paths, whatever order it settles equal nodes in. The bound is inclusive,
    as scipy's ``limit`` is, and every prefix of a path is no longer than the
    path, so every node within ``cap`` is found, at that distance. Weights must
    not be negative (the caller checks): a negative edge would let a settled
    node improve and be pushed again past the heap's bound.
    """
    n = indptr.size - 1
    dist = np.full(n, np.inf, np.float64)
    touched = np.empty(n, np.int32)
    # One push per directed edge at most: an edge relaxes only when its
    # tail settles, and a node settles once per seed.
    heap_d = np.empty(indices.size + 1, np.float64)
    heap_v = np.empty(indices.size + 1, np.int32)
    for si in range(seeds.size):
        seed = seeds[si]
        offset = offsets[si]
        n_touched = 0
        heap_size = 1
        heap_d[0] = 0.0
        heap_v[0] = seed
        dist[seed] = 0.0
        touched[n_touched] = seed
        n_touched += 1
        while heap_size > 0:
            best_d = heap_d[0]
            best_v = heap_v[0]
            heap_size -= 1
            heap_d[0] = heap_d[heap_size]
            heap_v[0] = heap_v[heap_size]
            i = 0
            while True:
                left = 2 * i + 1
                right = left + 1
                smallest = i
                if left < heap_size and heap_d[left] < heap_d[smallest]:
                    smallest = left
                if right < heap_size and heap_d[right] < heap_d[smallest]:
                    smallest = right
                if smallest == i:
                    break
                heap_d[i], heap_d[smallest] = heap_d[smallest], heap_d[i]
                heap_v[i], heap_v[smallest] = heap_v[smallest], heap_v[i]
                i = smallest
            if best_d > dist[best_v]:
                continue  # stale heap entry (lazy deletion)
            total = best_d + offset
            if total < out[best_v]:
                out[best_v] = total
            for k in range(indptr[best_v], indptr[best_v + 1]):
                neighbour = indices[k]
                relaxed = best_d + weights[k]
                if relaxed <= cap and relaxed < dist[neighbour]:
                    if dist[neighbour] == np.inf:
                        touched[n_touched] = neighbour
                        n_touched += 1
                    dist[neighbour] = relaxed
                    heap_d[heap_size] = relaxed
                    heap_v[heap_size] = neighbour
                    j = heap_size
                    heap_size += 1
                    while j > 0:
                        parent = (j - 1) // 2
                        if heap_d[parent] <= heap_d[j]:
                            break
                        heap_d[parent], heap_d[j] = heap_d[j], heap_d[parent]
                        heap_v[parent], heap_v[j] = heap_v[j], heap_v[parent]
                        j = parent
        for t in range(n_touched):
            dist[touched[t]] = np.inf  # clear only what this seed touched
