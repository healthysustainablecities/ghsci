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

The rows of a columnar batch stay adapter-side: their apply IS engine tuning
(Arrow registration vs ``unnest`` casts), not shared composition. The grid's part of
a batch of either form comes after its rows, and is here once (``apply_grid``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from functools import partial
from typing import Any

from ghsci.spatial.lattice import Lattice
from ghsci.storage._batch_resolver import (
    build_feature_reference_map,
    resolve_observation_writes,
    resolve_relationship_writes,
)
from ghsci.storage.grid_layers import GridLayers

__all__ = [
    "LazyApplied",
    "apply_grid",
    "apply_row_batch",
    "layer_values",
    "writes_grid",
]


class LazyApplied(Mapping[str, Any]):
    """A loader's ``applied``: each kind of row read from canonical state the
    first time a downstream loader asks for it, not when the loader is reused or
    its batch saved (nearly every saved observation has no reader: a city's heat
    values were 3.8 s of reading back, unread).

    Most reuses have no reader at all (a GTFS-only change reuses the grid, and
    the sample points that read it reuse too), and the rows of a city's grid
    and population are the bulk of a reused data preparation's time. Read once,
    then kept: a second reader gets the same list."""

    def __init__(self, loaders: Mapping[str, Callable[[], Any]]) -> None:
        self._loaders = dict(loaders)
        self._rows: dict[str, Any] = {}

    def __getitem__(self, key: str) -> Any:
        if key not in self._rows:
            self._rows[key] = self._loaders[key]()
        return self._rows[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._loaders)

    def __len__(self) -> int:
        return len(self._loaders)


def writes_grid(batch: Any) -> bool:
    """Whether a batch of either form holds grid squares."""
    if isinstance(batch.features, list):
        return any(f.type_slug == "grid_cell" for f in batch.features)
    return bool(batch.features.type_slug == "grid_cell")


def layer_values(layers: GridLayers, keys: list[str]) -> dict[str, Any]:
    """``applied["grid_layers"]``: each key's value of each square, nulls included."""
    return {key: layers.values(key, include_nulls=True) for key in keys}


def apply_grid(backend: Any, batch: Any, applied: Mapping[str, Any]) -> LazyApplied:
    """The grid's part of a batch of either form, in the transaction that wrote its
    rows (``applied``): the record of the squares, then the layers, under the ids the
    squares were stored with."""
    if writes_grid(batch):
        recorded = batch.details_json.get("lattice")
        lattice = None
        if recorded is not None:
            a, b, c, d, e, f = (float(v) for v in recorded["transform"])
            lattice = Lattice(str(recorded["crs"]), (a, b, c, d, e, f))
        backend.grid_layers.record_grid(lattice)
    if batch.grid_layers:
        given = batch.features
        given = [f.id for f in given] if isinstance(given, list) else given.ids
        stored = dict(zip(given, (row.id for row in applied["features"]), strict=True))
        for layer in batch.grid_layers:
            ids = [stored.get(fid, fid) for fid in layer.feature_ids]
            backend.grid_layers.put(replace(layer, feature_ids=ids))
    keys = [layer.attribute_key for layer in batch.grid_layers]
    return LazyApplied(
        {
            **{kind: partial(applied.__getitem__, kind) for kind in applied},
            "grid_layers": lambda: layer_values(backend.grid_layers, keys),
        }
    )


def _refuse_grid_rows(backend: Any, batch: Any) -> None:
    """Raise if an observation is a value of the grid: those are layers. The squares
    are read only when an observation on a feature of another loader could be one."""
    elsewhere = {f.id for f in batch.features if f.type_slug != "grid_cell"}
    unsure = [o for o in batch.observations if o.feature_id not in elsewhere]
    if not unsure:
        return
    squares = {f.id for f in batch.features if f.type_slug == "grid_cell"}
    squares.update(
        backend.feature.list_current_feature_ids(feature_type_slug="grid_cell")
    )
    for observation in unsure:
        if observation.feature_id in squares:
            raise ValueError(
                f"{observation.attribute_key!r} on the grid is a layer, not an "
                "observation: give it as a GridLayerWrite"
            )


def apply_row_batch(backend: Any, batch: Any) -> LazyApplied:
    """Apply a row-form ``CuratedWriteBatch`` atomically through ``backend``'s
    ports: its rows, and the layers it retires. See the module docstring for why the
    ordering is load-bearing."""
    with backend.unit_of_work():
        _refuse_grid_rows(backend, batch)
        feature_writes = list(batch.features)
        features, retired = backend.feature.apply_features(feature_writes)
        ref_map = build_feature_reference_map(feature_writes, features)
        # Scoped to what this batch retired, as the columnar apply is. The
        # whole-database anti-joins this replaced read every current observation
        # and edge of the project for each batch, however small: on Mexico City
        # (6.5 M feature rows, 2.9 M current edges) about 16 s, against a few ms
        # scoped (a second for a region, whose cells' containment edges it does
        # retire). Earlier applies swept their own, and the startup reconcile
        # audits any residue.
        backend.feature.retire_dependents_of(retired)
        # By key, so on every kind of place; a layer goes on its own.
        scopes = batch.retired_observation_scopes
        for attribute_key in {key for slug, key in scopes if slug != "grid_cell"}:
            backend.observation.retire_current_observations_of_key(attribute_key)
        observation_ids = backend.observation.write_current_observations(
            resolve_observation_writes(batch.observations, ref_map)
        )
        relationships = backend.feature_relationship.bulk_upsert_current_relationships(
            resolve_relationship_writes(batch.relationships, ref_map)
        )
        backend.grid_layers.retire([key for slug, key in scopes if slug == "grid_cell"])
    return LazyApplied(
        {
            "features": lambda: features,
            "observations": lambda: backend.observation.list_observations_by_ids(
                observation_ids
            ),
            "relationships": lambda: relationships,
        }
    )
