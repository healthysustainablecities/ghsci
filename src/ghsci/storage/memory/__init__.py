"""In-memory storage adapter — all 15 per-project ports + 1 global
port have real implementations as of M4 slice 7.

Used by the Tier 3 contract suite (parametrized over
``[memory, duckdb]``) and by unit tests that don't need a real
DuckDB file. Production deployments use DuckDB per
``docs/architecture/02_DATABASE_ARCHITECTURE.md``.

**Transactional asymmetry vs. DuckDB**: this backend mutates plain
Python dicts. Each ``dict[k] = v`` and ``del dict[k]`` is a single
bytecode-level operation; partial-failure mid-statement isn't a real
risk in CPython. The DuckDB adapter wraps multi-statement write paths
in ``ghsci.storage.duckdb.transactions.atomic()`` to roll back on
partial failure (e.g. mid-batch constraint violation). Adding
deepcopy-based rollback to this in-memory test backend would impose
runtime cost and complexity for no production-correctness benefit, so
contract tests that exercise rollback semantics on duckdb skip on
memory with ``pytest.skip("rollback semantics are duckdb-specific")``
(see ``tests/contract/test_atomicity_contract.py``).

Application-layer FK validation (e.g. ``IndicatorResultRepository``
checking that every ``feature_id`` exists in ``curated.feature``)
*is* applied uniformly across both backends — that invariant matters
in production regardless of partial-failure semantics.
"""

from ghsci.storage.memory.backend import MemoryBackend, MemoryProjectBackend

__all__ = ["MemoryBackend", "MemoryProjectBackend"]
