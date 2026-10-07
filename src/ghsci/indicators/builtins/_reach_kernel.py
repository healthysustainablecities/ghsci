"""Compiled kernel of the neighbourhood-density search.

Imported lazily by ``reached_cell_means``, so importing ``_accessibility_core``
compiles nothing. Module-level functions, so numba's disk cache holds.
"""

from __future__ import annotations

import numpy as np
from numba import njit


@njit(cache=True, nogil=True)
def fsum_cells(
    values: np.ndarray,
    cells: np.ndarray,
    count: int,
    column: int,
    partials: np.ndarray,
) -> float:
    """``math.fsum(values[cells[:count], column])``, bit for bit.

    A line-for-line port of ``math_fsum`` in CPython 3.13's
    ``Modules/mathmodule.c``: Shewchuk's exact partials, the half-even
    fix-up across partials, and the same handling of inf, nan and
    intermediate overflow. Being correctly rounded, the result does not
    depend on the order of the terms, so the cells can be summed in the
    order the search reached them. Only the partials buffer differs:
    CPython grows it on demand, this one is sized for the worst case.
    """
    n = 0
    special_sum = 0.0
    inf_sum = 0.0
    for t in range(count):
        x: float = values[cells[t], column]
        xsave = x
        i = 0
        for j in range(n):
            y: float = partials[j]
            if abs(x) < abs(y):
                x, y = y, x
            hi = x + y
            yr = hi - x
            lo = y - yr
            if lo != 0.0:
                partials[i] = lo
                i += 1
            x = hi
        n = i
        if x != 0.0:
            if not np.isfinite(x):
                # Either intermediate overflow or an inf / nan term.
                if np.isfinite(xsave):
                    raise OverflowError("intermediate overflow in fsum")
                if np.isinf(xsave):
                    inf_sum += xsave
                special_sum += xsave
                n = 0
            else:
                partials[n] = x
                n += 1
    if special_sum != 0.0:
        if np.isnan(inf_sum):
            raise ValueError("-inf + inf in fsum")
        return special_sum
    hi = 0.0
    lo = 0.0
    if n > 0:
        n -= 1
        hi = partials[n]
        while n > 0:
            x = hi
            n -= 1
            y = partials[n]
            hi = x + y
            yr = hi - x
            lo = y - yr
            if lo != 0.0:
                break
        if n > 0 and (
            (lo < 0.0 and partials[n - 1] < 0.0) or (lo > 0.0 and partials[n - 1] > 0.0)
        ):
            y = lo * 2.0
            x = hi + y
            yr = x - hi
            if y == yr:
                hi = x
    return hi


@njit(cache=True, nogil=True)
def reached_cell_means_chunk(
    indptr: np.ndarray,
    indices: np.ndarray,
    weights: np.ndarray,
    cell_ptr: np.ndarray,
    cell_idx: np.ndarray,
    values: np.ndarray,
    sources: np.ndarray,
    cutoff: float,
    out: np.ndarray,
) -> None:
    """Bounded Dijkstra per source, reduced in place to ``out[si, :]``.

    A source settles a node at most once, and only within ``cutoff``
    (inclusive); the cells of every settled node are counted once each,
    and each column of ``values`` is averaged with ``_fsum`` over those of
    them that hold a value in that column: NaN is "unknown" and is skipped
    by its own column only, so an unknown population never thins out the
    intersection density beside it. A column with no value among the
    reached cells (or a source that reaches no cell) is NaN, not 0.
    Nothing per (source, node) pair leaves the kernel.
    """
    n = indptr.size - 1
    dist = np.full(n, np.inf, np.float64)
    touched = np.empty(n, np.int32)
    # One push per directed edge at most: an edge relaxes only when its
    # tail settles, and a node settles once per source.
    heap_d = np.empty(indices.size + 1, np.float64)
    heap_v = np.empty(indices.size + 1, np.int32)
    # The last source that counted each cell, so a cell reached through
    # many nodes counts once per source without clearing anything.
    counted_by = np.full(values.shape[0], -1, np.int64)
    cells = np.empty(values.shape[0], np.int32)
    known = np.empty(values.shape[0], np.int32)
    # fsum's partials never overlap, so there is at most one per bit
    # position a double can hold (2**-1074 .. 2**1023).
    partials = np.empty(2098, np.float64)
    for si in range(sources.size):
        source = sources[si]
        n_cells = 0
        n_touched = 0
        heap_size = 1
        heap_d[0] = 0.0
        heap_v[0] = source
        dist[source] = 0.0
        touched[n_touched] = source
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
            for q in range(cell_ptr[best_v], cell_ptr[best_v + 1]):
                cell = cell_idx[q]
                if counted_by[cell] != si:
                    counted_by[cell] = si
                    cells[n_cells] = cell
                    n_cells += 1
            for k in range(indptr[best_v], indptr[best_v + 1]):
                neighbour = indices[k]
                relaxed = best_d + weights[k]
                if relaxed <= cutoff and relaxed < dist[neighbour]:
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
            dist[touched[t]] = np.inf  # clear only what this source touched
        for column in range(values.shape[1]):
            n_known = 0
            for t in range(n_cells):
                if not np.isnan(values[cells[t], column]):
                    known[n_known] = cells[t]
                    n_known += 1
            if n_known > 0:
                out[si, column] = (
                    fsum_cells(values, known, n_known, column, partials) / n_known
                )
            else:
                out[si, column] = np.nan
