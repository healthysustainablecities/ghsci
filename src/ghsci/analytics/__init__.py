"""Read side of the analytics lane.

The store is the system of record and answers the request path. This package
answers the other kind of question — the batch one, over a whole city or across
cities — from the immutable GeoParquet snapshots the build plane publishes, so
that work never competes with serving for the transactional database.
"""

from ghsci.analytics.snapshots import (
    GenerationSnapshot,
    SnapshotNotFoundError,
    open_generation_snapshot,
)

__all__ = [
    "GenerationSnapshot",
    "SnapshotNotFoundError",
    "open_generation_snapshot",
]
