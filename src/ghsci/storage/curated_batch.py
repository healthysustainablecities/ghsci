"""The one composition of a loader step's curated writes — shared, not copied.

Both adapters used to carry a byte-similar ~22-line body self-described as
"identical … deliberately so". Identical-on-purpose DOMAIN logic duplicated
per adapter is the drift class the port layer exists to prevent, so the
composition lives here once, over the ports plus ``unit_of_work()``.

The ordering IS the domain logic: features first, then the two
retire-orphans sweeps, then the dependent rows — because an observation or
edge whose feature was just retired must not outlive it, and the sweeps can
only see which features survived after they are written. The resolver maps a
batch's PROVISIONAL feature ids to the ids actually persisted, so dependent
rows point at the right rows even when a feature was replaced under a fresh
id. ``unit_of_work()`` makes it one transaction on either engine (DuckDB's
delegates to the reentrant ``atomic()``; Postgres nests repository
savepoints inside the claimed connection).

Columnar batches stay adapter-side: their apply IS engine tuning
(Arrow registration vs ``unnest`` casts), not shared composition.
"""

from __future__ import annotations

from typing import Any

from ghsci.storage._batch_resolver import (
    build_feature_reference_map,
    resolve_observation_writes,
    resolve_relationship_writes,
)

__all__ = ["apply_row_batch"]


def apply_row_batch(backend: Any, batch: Any) -> dict[str, list[Any]]:
    """Apply a row-form ``CuratedWriteBatch`` atomically through ``backend``'s
    ports. See the module docstring for why the ordering is load-bearing."""
    with backend.unit_of_work():
        feature_writes = list(batch.features)
        features = backend.feature.bulk_insert_features(feature_writes)
        ref_map = build_feature_reference_map(feature_writes, features)
        # ponytail: full-database sweeps on the ROW path (the columnar apply
        # scopes to its own retirements). Row batches are the small/legacy
        # loaders; scope these too if a profile ever shows them hot — needs
        # bulk_insert_features to surface which ids it retired.
        backend.observation.retire_current_for_retired_features()
        backend.feature_relationship.retire_current_for_retired_features()
        observations = backend.observation.bulk_upsert_current_observations(
            resolve_observation_writes(batch.observations, ref_map)
        )
        relationships = backend.feature_relationship.bulk_upsert_current_relationships(
            resolve_relationship_writes(batch.relationships, ref_map)
        )
    return {
        "features": features,
        "observations": observations,
        "relationships": relationships,
    }
