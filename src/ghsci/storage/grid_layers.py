"""The values on the grid: one raster file per layer, and the row that names it
(ADR 0028). The only code that stores or reads them; each edition gives the SQL of
the records (``GridRecords``)."""

from __future__ import annotations

import logging
import math
import threading
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from operator import attrgetter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol

import numpy as np

from ghsci._hashing import canonical_json
from ghsci.spatial.grid_file import (
    STATE_OF,
    GridWindow,
    grid_digest,
    layer_digest,
    layer_file,
    read_grid_file,
    write_grid_file,
)
from ghsci.spatial.lattice import Lattice
from ghsci.storage.errors import GridLayerUnavailable
from ghsci.storage.ids import DataSourceId, FeatureId, IngestionRunId, ScenarioId
from ghsci.storage.interfaces.feature import FeatureRepository
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultRepository,
    IndicatorResultSetRow,
)
from ghsci.storage.interfaces.observation import QualityFlag
from ghsci.storage.interfaces.serving import ServingComparisonRow

if TYPE_CHECKING:
    import pyarrow as pa

    from ghsci.storage.interfaces.backend import ProjectBackend

_log = logging.getLogger(__name__)

_GRID = "grid_cell"

#: The columns of ``observations.parquet``, in order.
_OBSERVATION_COLUMNS = [
    "feature_id",
    "attribute_key",
    "value_type",
    "value_numeric",
    "value_text",
    "value_json",
    "unit",
    "quality_flag",
]

LayerProblem = Literal["missing", "damaged", "other_grid"]


@dataclass(frozen=True)
class GridLayerWrite:
    """One value per square, by feature id, in any order. A NaN is a null, and every
    other value ``ok``: no input has another flag. A square not named has no
    record."""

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

    def result_digests(self) -> set[str]:
        """The digest of every layer a result set names."""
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

    @cached_property
    def position(self) -> dict[FeatureId, int]:
        return {fid: i for i, fid in enumerate(self.ids)}

    @cached_property
    def text_ids(self) -> pa.Array:
        import pyarrow as pa

        return pa.array([str(fid) for fid in self.ids], pa.string())


class _Indexes:
    """The grids read last, up to ``max_squares`` in all, for every handle of the
    process: a handle can last one request. A digest covers all an index holds, so
    an entry is never another grid's."""

    def __init__(self, max_squares: int) -> None:
        self._max_squares = max_squares
        self._kept: OrderedDict[str, _GridIndex] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, digest: str) -> _GridIndex | None:
        with self._lock:
            index = self._kept.get(digest)
            if index is not None:
                self._kept.move_to_end(digest)
            return index

    def put(self, index: _GridIndex) -> None:
        with self._lock:
            self._kept[index.digest] = index
            self._kept.move_to_end(index.digest)
            while (
                len(self._kept) > 1
                and sum(len(kept.ids) for kept in self._kept.values())
                > self._max_squares
            ):
                self._kept.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._kept.clear()


# The largest region so far has 1.4 million squares, about 0.3 kB each here.
_INDEXES = _Indexes(max_squares=2_000_000)


class _Squares(NamedTuple):
    """The squares a layer has a record for, ``at`` those places of ``grid``: each
    one's value, NaN for a null, and its state."""

    grid: _GridIndex
    at: np.ndarray
    value: np.ndarray
    state: np.ndarray

    def values(self, *, include_nulls: bool) -> dict[FeatureId, float | None]:
        return {
            fid: None if math.isnan(value) else value
            for fid, value in zip(
                (self.grid.ids[i] for i in self.at.tolist()),
                self.value.tolist(),
                strict=True,
            )
            if include_nulls or not math.isnan(value)
        }

    def table(self, **constants: str | None) -> pa.Table:
        """``feature_id``, a text column per constant, then ``value_numeric``."""
        import pyarrow as pa

        return pa.table(
            {
                "feature_id": self.grid.text_ids.take(pa.array(self.at)),
                **{
                    name: pa.repeat(pa.scalar(text, pa.string()), len(self.at))
                    for name, text in constants.items()
                },
                "value_numeric": pa.array(self.value, from_pandas=True),
            }
        )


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

    def grid(self) -> GridRow | None:
        """The stored grid; ``None`` before any."""
        return self._records.grid()

    def mask(self, ids: Collection[FeatureId] | None) -> tuple[GridWindow, np.ndarray]:
        """The squares a layer's file covers, and 1 at each one of ``ids``, or at
        every square of the grid without it."""
        index = self._need_index()
        inside = np.zeros(index.window.shape, dtype=np.uint8)
        inside[index.rows, index.cols] = [
            ids is None or fid in ids for fid in index.ids
        ]
        return index.window, inside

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
        digest, grid = self.put_result(write.feature_ids, write.values)
        row = GridInputRow(
            attribute_key=write.attribute_key,
            digest=digest,
            grid_digest=grid,
            unit=write.unit,
            lineage_json=write.lineage_json,
            source_id=write.source_id,
            ingestion_run_id=write.ingestion_run_id,
        )
        old = self.input(write.attribute_key)
        if old is not None:
            # As JSON, which is how a stored lineage comes back.
            old = old._replace(ingestion_run_id=row.ingestion_run_id)
            if canonical_json(old) == canonical_json(row):
                return
        self._records.put_input(row)

    def put_result(
        self,
        feature_ids: Sequence[FeatureId],
        values: np.ndarray,
        flags: Mapping[FeatureId, QualityFlag] | None = None,
    ) -> tuple[str, str]:
        """Write the file of an indicator's values, given as in ``GridLayerWrite``,
        unless it is there and holds them. ``flags`` names the squares whose value is not ``ok``.

        Returns the digests of the layer and of its grid, for ``complete_result_set``:
        until the set names the file, it is one ``prune`` removes."""
        if self._directory is None:
            raise RuntimeError("this handle has no artifact folder for grid layers")
        index = self._need_index()
        value, state = _place(feature_ids, values, flags or {}, index)
        digest = layer_digest(index.digest, value, state)
        if self.problem(digest, index.digest) is not None:
            self._directory.mkdir(parents=True, exist_ok=True)
            path = layer_file(self._directory, digest)
            write_grid_file(path, index.window, value, state)
        return digest, index.digest

    def write_file(
        self, path: Path, feature_ids: Sequence[FeatureId], values: np.ndarray
    ) -> None:
        """Write the file ``put_result`` would of these values, at ``path`` and
        outside the store: a square not named has no value. Atomic."""
        index = self._need_index()
        value, state = _place(feature_ids, values, {}, index)
        write_grid_file(path, index.window, value, state)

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
        digests = {digest for key in self.keys() if (digest := self.digest(key))}
        return [layer_file(self._directory, digest) for digest in digests]

    def result_files(self, result_sets: Iterable[IndicatorResultSetRow]) -> list[Path]:
        """The file every one of ``result_sets`` names, there or not: one that is gone
        must leave the phase that records it out of date."""
        if self._directory is None:
            return []
        digests = {s.grid_layer_digest for s in result_sets if s.grid_layer_digest}
        return [layer_file(self._directory, digest) for digest in digests]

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
        return self._input_squares(key).values(include_nulls=include_nulls)

    def _input_squares(self, key: str) -> _Squares:
        def layer() -> tuple[str, str] | None:
            row = self._layer(key)
            return None if row is None else (row.digest, row.grid_digest)

        return self._read(
            layer,
            f"the grid layer {key!r}",
            "data preparation",
            {"attribute_key": key},
        )

    def readable(
        self, result_sets: Iterable[IndicatorResultSetRow]
    ) -> list[IndicatorResultSetRow]:
        """Those of ``result_sets`` whose values are there: every one that names no
        layer, and those whose layer can be read. The files are not opened."""
        grid = self._records.grid()
        return [
            s
            for s in result_sets
            if s.grid_layer_digest is None
            or self._is_there(grid, s.grid_layer_digest, s.grid_digest)
        ]

    def holds(self, result_set: IndicatorResultSetRow) -> bool:
        """``readable`` for one set, its file opened too: whether a run may keep it."""
        digest = result_set.grid_layer_digest
        return digest is None or self.problem(digest, result_set.grid_digest) is None

    def result_values(
        self, result_set: IndicatorResultSetRow, *, include_nulls: bool = False
    ) -> dict[FeatureId, float | None]:
        """The values of a result on the grid, read as ``values`` reads an input's."""
        return self._result_squares(result_set).values(include_nulls=include_nulls)

    def _result_squares(self, result_set: IndicatorResultSetRow) -> _Squares:
        digest, grid = result_set.grid_layer_digest, result_set.grid_digest

        def layer() -> tuple[str, str] | None:
            if digest is None or grid is None or not self._current(digest, grid):
                return None
            return digest, grid

        return self._read(
            layer,
            f"the result of {result_set.indicator_slug!r} on the grid",
            "the analysis",
            {"indicator_slug": result_set.indicator_slug},
        )

    def problem(self, digest: str, grid_digest: str | None) -> LayerProblem | None:
        """Why the layer ``digest`` of the grid ``grid_digest`` cannot be read; ``None``
        when it can. Opens the file."""
        grid = self._records.grid()
        if grid is None or grid.grid_digest != grid_digest:
            return "other_grid"
        if not self._is_there(grid, digest, grid_digest) or self._directory is None:
            return "missing"
        try:
            read_grid_file(layer_file(self._directory, digest), grid_digest, digest)
        except OSError:
            return "damaged"
        return None

    def remove(self, digest: str) -> None:
        """Remove a damaged file: the phase that recorded it is then out of date, and
        the ordinary run makes it again. A file the system does not let us read stays,
        as its values may be good."""
        if self._directory is None:
            return
        path = layer_file(self._directory, digest)
        try:
            path.read_bytes()
        except OSError as exc:
            _log.warning("the grid layer %s cannot be read and stays: %s", path, exc)
            return
        path.unlink(missing_ok=True)

    def _read(
        self,
        layer: Callable[[], tuple[str, str] | None],
        name: str,
        again: str,
        context: dict[str, Any],
    ) -> _Squares:
        """The squares of the layer ``layer`` finds, by its digest and its grid's.
        ``name`` and ``again``, the run that makes it, word the error."""
        unreadable: OSError | None = None
        # Twice: a writer may replace the grid or the layer between the reads.
        for _ in range(2):
            found_layer, index = layer(), self._current_index()
            if found_layer is None or self._directory is None:
                break
            digest, grid = found_layer
            if index is None or index.digest != grid:
                continue
            path = layer_file(self._directory, digest)
            try:
                value, state = read_grid_file(path, grid, digest)
            except OSError as exc:
                unreadable = exc if path.is_file() else None
                continue
            found = state[index.rows, index.cols]
            at = np.flatnonzero(found)
            return _Squares(
                index,
                at,
                value[index.rows[at], index.cols[at]],
                found[at],
            )
        if unreadable is None:
            why = f"{name} is not computed for the current grid"
        else:
            why = (
                f"{name} cannot be read from its file, grid/{path.name}. If the file "
                "is damaged, repair the project in Settings, Maintenance, and run "
                f"{again} again"
            )
        raise GridLayerUnavailable(why, context=context) from unreadable

    def table(self, key: str) -> pa.Table:
        """The layer as rows of ``observations.parquet``, by feature id. Raises as
        ``values`` does."""
        import pyarrow as pa

        squares = self._input_squares(key)
        row = self.input(key)
        assert row is not None  # its squares were just read
        flag_of = {state: flag for flag, state in STATE_OF.items()}
        flags = pa.array([flag_of[s] for s in squares.state.tolist()], pa.string())
        return (
            squares.table(
                attribute_key=key,
                value_type="numeric",
                value_text=None,
                value_json=None,
                unit=row.unit,
            )
            .append_column("quality_flag", flags)
            .select(_OBSERVATION_COLUMNS)
        )

    def result_table(self, result_set: IndicatorResultSetRow) -> pa.Table:
        """A result on the grid as rows of ``indicator_results.parquet``, by feature id.
        Raises as ``values`` does."""
        return self._result_squares(result_set).table(
            indicator_slug=result_set.indicator_slug,
            network_mode=result_set.network_mode,
            result_set_id=str(result_set.id),
        )

    def prune(self, kept: Collection[str]) -> int:
        """Remove the files that no input row or result set names and that are not
        ``kept`` (digests: those the map draws), and the temporary files of a write
        that died; how many. Never beside a writer: it may be about to name an old
        file.
        Nothing goes without a grid record: Postgres answers a user who may not see
        the project with no rows, not with an error."""
        if self._directory is None or self._records.grid() is None:
            return 0
        digests = {row.digest for row in self._records.inputs()}
        digests |= self._records.result_digests() | set(kept)
        named = {layer_file(self._directory, digest) for digest in digests}
        stale = [p for p in self._directory.glob("*.tif") if p not in named]
        stale += self._directory.glob(".*.tmp")
        for path in stale:
            path.unlink(missing_ok=True)
        return len(stale)

    def _layer(self, key: str) -> GridInputRow | None:
        """The row of ``key`` if it is of the current grid and its file is there."""
        row = self.input(key)
        if row is None or not self._current(row.digest, row.grid_digest):
            return None
        return row

    def _current(self, digest: str, grid_digest: str) -> bool:
        return self._is_there(self._records.grid(), digest, grid_digest)

    def _is_there(
        self, grid: GridRow | None, digest: str, grid_digest: str | None
    ) -> bool:
        """Whether the layer ``digest`` is of ``grid``, the current one, and its file
        is there."""
        return (
            grid is not None
            and grid.grid_digest == grid_digest
            and self._directory is not None
            and layer_file(self._directory, digest).is_file()
        )

    def _current_index(self) -> _GridIndex | None:
        """The index of the stored grid. ``None`` with no
        grid, or when the squares are no longer those it was recorded with."""
        grid = self._records.grid()
        if grid is None:
            return None
        index = _INDEXES.get(grid.grid_digest)
        if index is None:
            try:
                index = self._read_index(grid.lattice)
            except ValueError:
                # The squares were replaced between its two queries.
                return None
            if index is None or index.digest != grid.grid_digest:
                return None
            _INDEXES.put(index)
        return index

    def _need_index(self) -> _GridIndex:
        index = self._current_index()
        if index is None:
            raise ValueError(
                "the project has no grid, or its squares changed after it was recorded"
            )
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
        ids = sorted(row_of, key=attrgetter("int"))  # 4 times faster than by UUID
        refusal = "each square of the grid needs its own row and column"
        places = [[of.get(fid) for fid in ids] for of in (row_of, col_of)]
        if any(None in place for place in places):
            raise ValueError(refusal)
        rows, cols = (np.array(place, dtype=np.int64) for place in places)
        row0, col0 = int(rows.min()), int(cols.min())
        width = int(cols.max()) - col0 + 1
        if np.unique((rows - row0) * width + cols - col0).size != len(ids):
            raise ValueError(refusal)
        return _GridIndex(
            digest=grid_digest(lattice, ids, rows, cols),
            ids=ids,
            rows=rows - row0,
            cols=cols - col0,
            window=GridWindow(lattice, row0, col0, (int(rows.max()) - row0 + 1, width)),
        )


def result_set_values(
    backend: ProjectBackend,
    result_set: IndicatorResultSetRow,
    *,
    include_nulls: bool = False,
) -> dict[FeatureId, float | None]:
    """The values of any result set, from its layer or from its rows; the nulls too, as
    ``None``, when asked. Raises ``GridLayerUnavailable`` when its layer cannot be
    read."""
    if result_set.grid_layer_digest is not None:
        return backend.grid_layers.result_values(
            result_set, include_nulls=include_nulls
        )
    return backend.indicator_result.list_values_for_set(
        result_set.id, include_nulls=include_nulls
    )


def compare_grid_results(
    results: IndicatorResultRepository,
    layers: GridLayers,
    *,
    indicator_slug: str,
    scenario_id: ScenarioId,
    network_mode: str,
) -> list[ServingComparisonRow] | None:
    """The squares with a record in the current result of the baseline and in the
    scenario's, by id; ``None`` unless both are layers."""
    sets = [
        results.current_succeeded_sets_by_slug(
            network_mode=network_mode, scenario_id=scenario
        ).get(indicator_slug)
        for scenario in (None, scenario_id)
    ]
    if any(s is None or s.grid_layer_digest is None for s in sets):
        return None
    base, scen = (layers.result_values(s, include_nulls=True) for s in sets if s)
    return [
        ServingComparisonRow(
            feature_id=fid,
            indicator_slug=indicator_slug,
            scenario_id=scenario_id,
            baseline_value_numeric=was,
            scenario_value_numeric=(now := scen[fid]),
            delta_numeric=None if was is None or now is None else now - was,
        )
        for fid, was in base.items()
        if fid in scen
    ]


def _place(
    ids: Sequence[FeatureId],
    values: np.ndarray,
    flags: Mapping[FeatureId, QualityFlag],
    index: _GridIndex,
) -> tuple[np.ndarray, np.ndarray]:
    """The value and state rasters, each value on the square of its id."""
    values = np.asarray(values, dtype=np.float64)
    if values.shape != (len(ids),):
        raise ValueError(f"{len(ids)} squares but values of shape {values.shape}")
    if np.isinf(values).any():
        raise ValueError("a value is infinite")
    if ids == index.ids:  # what a kernel over the whole grid gives
        at = np.arange(len(ids))
    else:
        try:
            at = np.array([index.position[fid] for fid in ids], dtype=np.int64)
        except KeyError as exc:
            raise ValueError(f"{exc.args[0]} is not a square of the grid") from None
        if np.unique(at).size != at.size:
            raise ValueError("a square is given two values")
    value = np.full(index.window.shape, np.nan)
    state = np.zeros(index.window.shape, dtype=np.uint8)
    where = index.rows[at], index.cols[at]
    value[where] = values
    state[where] = np.where(np.isnan(values), STATE_OF["null"], STATE_OF["ok"])
    for fid, flag in flags.items():
        i = index.position[fid]
        square = index.rows[i], index.cols[i]
        if math.isnan(value[square]) or flag == "null":
            raise ValueError(f"{fid} is flagged {flag!r}, which needs a value")
        state[square] = STATE_OF[flag]
    return value, state
