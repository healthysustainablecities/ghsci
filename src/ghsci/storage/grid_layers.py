"""The values on the grid: one raster file per layer, and the row that names it
(ADR 0028). The only code that stores or reads them; each edition gives the SQL of
the records (``GridRecords``)."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

import numpy as np

from ghsci._hashing import canonical_json, tagged_digest
from ghsci.spatial.grid_file import (
    STATE_OF,
    GridWindow,
    layer_digest,
    read_grid_file,
    write_grid_file,
)
from ghsci.spatial.lattice import Lattice
from ghsci.storage.errors import GridLayerUnavailable
from ghsci.storage.ids import DataSourceId, FeatureId, IngestionRunId
from ghsci.storage.interfaces.feature import FeatureRepository

if TYPE_CHECKING:
    import pyarrow as pa

_GRID = "grid_cell"


def is_grid_layer(type_slug: str | None, attribute_key: str) -> bool:
    """Whether the values of ``attribute_key`` on ``type_slug`` are a layer. The
    population is still rows."""
    return type_slug == _GRID and attribute_key != "population_total"


@dataclass(frozen=True)
class GridLayerWrite:
    """One value per square, by feature id, in any order. A NaN is a null; a square
    not named has no record."""

    attribute_key: str
    unit: str | None
    lineage_json: dict[str, Any]
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    feature_ids: Sequence[FeatureId]
    values: np.ndarray


class GridRow(NamedTuple):
    lattice: Lattice
    grid_digest: str


class GridInputRow(NamedTuple):
    """The current file of an input key: ``digest`` names it, ``grid_digest`` the
    grid it was written for."""

    attribute_key: str
    digest: str
    grid_digest: str
    unit: str | None
    lineage_json: dict[str, Any]
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId


class GridRecords(Protocol):
    """The records of one project's grid: SQL only, one per edition."""

    def grid(self) -> GridRow | None: ...
    def put_grid(self, row: GridRow | None) -> None: ...
    def inputs(self) -> list[GridInputRow]: ...
    def put_input(self, row: GridInputRow) -> None: ...
    def delete_inputs(self, keys: Collection[str] | None = None) -> None:
        """The rows of ``keys``; every row without it."""
        ...


@dataclass(frozen=True)
class _GridIndex:
    """Where each square of one grid is: ``ids`` sorted, and the row and column of
    each inside ``window``."""

    digest: str
    ids: list[FeatureId]
    rows: np.ndarray
    cols: np.ndarray
    window: GridWindow


class GridLayers:
    """The grid layers of one project. ``directory`` holds the files; ``None`` for a
    handle built without a deployment, which has none."""

    def __init__(
        self,
        records: GridRecords,
        feature: FeatureRepository,
        directory: Path | None,
    ) -> None:
        self._records = records
        self._feature = feature
        self._directory = directory
        self._index: _GridIndex | None = None

    def lattice(self) -> Lattice | None:
        """The lattice of the stored grid; ``None`` before any grid."""
        grid = self._records.grid()
        return None if grid is None else grid.lattice

    def record_grid(self, lattice: Lattice | None) -> None:
        """Record the current squares, in ``lattice``, as the grid. Every layer of a
        grid that moved goes. Runs in the transaction that writes the squares."""
        grid = None
        if lattice is not None and (index := self._read_index(lattice)) is not None:
            grid = GridRow(lattice, index.digest)
        old = self._records.grid()
        if (None if old is None else old.grid_digest) == (
            None if grid is None else grid.grid_digest
        ):
            return
        self._records.delete_inputs()
        self._records.put_grid(grid)

    def put(self, write: GridLayerWrite) -> None:
        """Store a layer: the file, then its row. The same content and facts leave
        both as they are."""
        if self._directory is None:
            raise RuntimeError("this handle has no artifact folder for grid layers")
        index = self._current_index()
        if index is None:
            raise ValueError(
                "the project has no grid, or its squares changed after it was recorded"
            )
        value, state = _place(write, index)
        row = GridInputRow(
            attribute_key=write.attribute_key,
            digest=layer_digest(index.digest, value, state),
            grid_digest=index.digest,
            unit=write.unit,
            lineage_json=write.lineage_json,
            source_id=write.source_id,
            ingestion_run_id=write.ingestion_run_id,
        )
        path = self._directory / f"{row.digest}.tif"
        if not path.is_file():
            self._directory.mkdir(parents=True, exist_ok=True)
            write_grid_file(path, index.window, value, state)
        old = self.input(write.attribute_key)
        if old is not None:
            # As JSON, which is how a stored lineage comes back.
            old = old._replace(ingestion_run_id=row.ingestion_run_id)
            if canonical_json(old) == canonical_json(row):
                return
        self._records.put_input(row)

    def retire(self, keys: Collection[str]) -> None:
        """Leave ``keys`` with no layer."""
        self._records.delete_inputs(keys)

    def input(self, key: str) -> GridInputRow | None:
        """The row of ``key``, whether or not its layer can be read."""
        return next((r for r in self._records.inputs() if r.attribute_key == key), None)

    def digest(self, key: str) -> str | None:
        """The digest of ``key``'s layer; ``None`` unless it is of the current grid
        and its file is there."""
        row = self._layer(key)
        return None if row is None else row.digest

    def files(self) -> list[Path]:
        """The file of every layer that can be read."""
        if self._directory is None:
            return []
        digests = {self.digest(key) for key in self.keys()} - {None}
        return [self._directory / f"{digest}.tif" for digest in digests]

    def keys(self) -> list[str]:
        """Every key with a row, sorted. One whose layer cannot be read is here too,
        so a reader of them all can name it."""
        return sorted(r.attribute_key for r in self._records.inputs())

    def values(
        self, key: str, *, include_nulls: bool = False
    ) -> dict[FeatureId, float | None]:
        """Each square's value; the squares with a null too, as ``None``, when asked.
        Raises ``GridLayerUnavailable`` when there is no current layer, or its file
        cannot be read."""
        unreadable: OSError | None = None
        # Twice: a writer may replace the grid or the layer between the reads.
        for _ in range(2):
            row, index = self._layer(key), self._current_index()
            if row is None or self._directory is None:
                break
            if index is None or index.digest != row.grid_digest:
                continue
            path = self._directory / f"{row.digest}.tif"
            try:
                value, state = read_grid_file(path, row.grid_digest, row.digest)
            except OSError as exc:
                unreadable = exc if path.is_file() else None
                continue
            found = value[index.rows, index.cols]
            null = np.isnan(found)
            wanted = state[index.rows, index.cols] != 0
            if not include_nulls:
                wanted &= ~null
            return {
                index.ids[i]: None if null[i] else float(found[i])
                for i in np.flatnonzero(wanted)
            }
        if unreadable is None:
            why = f"the grid layer {key!r} is not computed for the current grid"
        else:
            why = (
                f"the grid layer {key!r} cannot be read from its file, "
                f"grid/{path.name}. If the file is damaged, remove it from the "
                "project's artifacts and run data preparation again"
            )
        raise GridLayerUnavailable(why, context={"attribute_key": key}) from unreadable

    def table(self, key: str) -> pa.Table:
        """The layer as rows of ``observations.parquet``, by feature id. Raises as
        ``values`` does."""
        import pyarrow as pa

        values = self.values(key, include_nulls=True)
        row = self.input(key)
        assert row is not None  # its values were just read
        n = len(values)
        text = pa.string()
        return pa.table(
            {
                "feature_id": pa.array([str(fid) for fid in values], text),
                "attribute_key": pa.array([key] * n, text),
                "value_type": pa.array(["numeric"] * n, text),
                "value_numeric": pa.array(values.values(), pa.float64()),
                "value_text": pa.nulls(n, text),
                "value_json": pa.nulls(n, text),
                "unit": pa.array([row.unit] * n, text),
                "quality_flag": pa.array(
                    ["null" if v is None else "ok" for v in values.values()], text
                ),
            }
        )

    def prune(self) -> int:
        """Remove the files no row names and the temporary files of a write that
        died; how many. Never beside a writer: it may be about to name an old file.
        Nothing goes without a grid record: Postgres answers a user who may not see
        the project with no rows, not with an error."""
        if self._directory is None or self._records.grid() is None:
            return 0
        named = {f"{row.digest}.tif" for row in self._records.inputs()}
        stale = [p for p in self._directory.glob("*.tif") if p.name not in named]
        stale += self._directory.glob(".*.tmp")
        for path in stale:
            path.unlink(missing_ok=True)
        return len(stale)

    def _layer(self, key: str) -> GridInputRow | None:
        """The row of ``key`` if it is of the current grid and its file is there."""
        grid, row, directory = self._records.grid(), self.input(key), self._directory
        if grid is None or row is None or directory is None:
            return None
        if row.grid_digest != grid.grid_digest:
            return None
        return row if (directory / f"{row.digest}.tif").is_file() else None

    def _current_index(self) -> _GridIndex | None:
        """The index of the stored grid, kept while its digest stands. ``None`` with no
        grid, or when the squares are no longer those it was recorded with."""
        grid = self._records.grid()
        if grid is None:
            return None
        index = self._index
        if index is None or index.digest != grid.grid_digest:
            try:
                index = self._read_index(grid.lattice)
            except ValueError:
                # The squares were replaced between its two queries.
                return None
            if index is None or index.digest != grid.grid_digest:
                return None
            self._index = index
        return index

    def _read_index(self, lattice: Lattice) -> _GridIndex | None:
        """The current squares in ``lattice``; ``None`` when there are none. Raises
        ``ValueError`` when they cannot be a raster."""
        row_of, col_of = (
            self._feature.list_current_feature_attribute(
                feature_type_slug=_GRID, attribute_key=key
            )
            for key in ("row", "col")
        )
        if not row_of:
            return None
        ids = sorted(row_of)
        places = [(row_of[fid], col_of.get(fid)) for fid in ids]
        if len(set(places)) != len(ids) or any(None in place for place in places):
            raise ValueError("each square of the grid needs its own row and column")
        rows, cols = np.array(places, dtype=np.int64).T
        row0, col0 = int(rows.min()), int(cols.min())
        return _GridIndex(
            # + 0.0: JSONB has no -0.0, so a stored lattice comes back without it.
            digest=tagged_digest(
                "grid",
                lattice.crs,
                [v + 0.0 for v in lattice.transform],
                list(zip(ids, rows.tolist(), cols.tolist(), strict=True)),
            ),
            ids=ids,
            rows=rows - row0,
            cols=cols - col0,
            window=GridWindow(
                lattice,
                row0,
                col0,
                (int(rows.max()) - row0 + 1, int(cols.max()) - col0 + 1),
            ),
        )


def _place(write: GridLayerWrite, index: _GridIndex) -> tuple[np.ndarray, np.ndarray]:
    """The value and state rasters of ``write``, each value on its own square."""
    values = np.asarray(write.values, dtype=np.float64)
    ids = write.feature_ids
    if values.shape != (len(ids),):
        raise ValueError(f"{len(ids)} squares but values of shape {values.shape}")
    if len(set(ids)) != len(ids):
        raise ValueError("a square is given two values")
    if np.isinf(values).any():
        raise ValueError("a value is infinite")
    position = {fid: i for i, fid in enumerate(index.ids)}
    try:
        at = np.array([position[fid] for fid in ids], dtype=np.int64)
    except KeyError as exc:
        raise ValueError(f"{exc.args[0]} is not a square of the grid") from None
    value = np.full(index.window.shape, np.nan)
    state = np.zeros(index.window.shape, dtype=np.uint8)
    where = index.rows[at], index.cols[at]
    value[where] = values
    state[where] = np.where(np.isnan(values), STATE_OF["null"], STATE_OF["ok"])
    return value, state
