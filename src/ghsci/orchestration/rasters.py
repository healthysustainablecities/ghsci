"""The value rasters the map reads, written once a run has published (ADR 0027).

Every current ``grid_cell`` result set, and the grid's population, is one float32
GeoTIFF in ``{artifact root}/rasters/{key}.tif``, the key a digest of everything the
file is written from. Each composite band the map shows is a hard link to its
loader's file, ``{layer key}.v{version}.b{band}.tif``. The directory is the record: a
file is written atomically, never rewritten, and the tile route finds it by its key
alone.
"""

from __future__ import annotations

import errno
import logging
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache, partial
from pathlib import Path
from typing import Any, NamedTuple
from uuid import UUID, uuid4

import numpy as np
import rasterio
from rasterio.transform import Affine

from ghsci._hashing import tagged_digest
from ghsci.indicators.reporting_scope import reporting_scope_feature_ids
from ghsci.spatial._publish import durable_link, durable_replace
from ghsci.spatial.lattice import Lattice
from ghsci.spatial.layer_registry import LAYER_REGISTRY
from ghsci.spatial.pmtiles import scope_digest
from ghsci.spatial.snapshots import published_result_sets
from ghsci.storage.errors import OrchestrationInvariantError
from ghsci.storage.grid_layers import result_set_values
from ghsci.storage.ids import IndicatorResultSetId
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.feature import BlockRule, block_rule

#: Bump whenever the writer, the encoding or the block rule changes: every key moves.
RASTER_FORMAT_VERSION = 2

GRID = "grid_cell"
POPULATION = "population_total"
#: An attribute raster is a count (the population): its blocks take the busiest cell.
_ATTRIBUTE_RULE: BlockRule = "peak"
_LAYER_KEY = re.compile(r"[0-9a-f]{16,64}")
#: A composite band's key (``composite_raster_key``); its one group is the band.
COMPOSITE_KEY = re.compile(rf"{_LAYER_KEY.pattern}\.v[0-9]+\.b([1-9][0-9]?)")

_log = logging.getLogger(__name__)


def rasters_dir(artifact_root: Path) -> Path:
    """The project's raster directory."""
    return artifact_root / "rasters"


def composite_raster_key(layer_key: str, band: int) -> str:
    """The key of band ``band`` (1-based) of the composite layer ``layer_key``."""
    return f"{layer_key}.v{RASTER_FORMAT_VERSION}.b{band}"


@dataclass(frozen=True)
class _KeyBase:
    """What the grid rasters' keys share: read once per publication.

    ``digest`` is a grid layer's (``GridLayers.digest``), read once and only for a key
    that holds it."""

    lattice: Lattice
    scope: str
    digest: Callable[[str], str | None]

    @classmethod
    def read(cls, project_backend: ProjectBackend) -> _KeyBase | None:
        lattice = project_backend.grid_layers.lattice()
        if lattice is None:
            return None
        return cls(
            lattice=lattice,
            scope=scope_digest(project_backend, GRID),
            digest=cache(project_backend.grid_layers.digest),
        )

    @classmethod
    def read_for_files(cls, project_backend: ProjectBackend) -> _KeyBase | None:
        """``read`` for the files' own upkeep, which says why it does nothing."""
        base = cls.read(project_backend)
        if base is None:
            _log.warning("no grid lattice recorded: the grid has no rasters")
        return base

    def key(self, identity: Any, rule: BlockRule) -> str | None:
        """``None`` for a weighted raster when the population is not stored."""
        people = self.digest(POPULATION) if rule == "weighted" else None
        if rule == "weighted" and people is None:
            return None
        return tagged_digest(
            "grid_raster",
            RASTER_FORMAT_VERSION,
            identity,
            rule,
            self.scope,
            [self.lattice.crs, list(self.lattice.transform)],
            people,
        )

    def attribute_key(self, attribute: str) -> str | None:
        """The key of the grid layer ``attribute``; ``None`` when it is not stored."""
        digest = self.digest(attribute)
        return (
            None if digest is None else self.key([attribute, digest], _ATTRIBUTE_RULE)
        )


def grid_raster_key(
    project_backend: ProjectBackend,
    result_set_id: UUID | None,
    *,
    attribute: str | None = None,
) -> str | None:
    """The key of the grid raster of ``result_set_id``, or of the grid layer
    ``attribute``: exactly one is given. ``None`` with no lattice, or when its layer
    cannot be read."""
    if (result_set_id is None) == (attribute is None):
        raise ValueError("give exactly one of result_set_id and attribute")
    if attribute is not None:
        base = _KeyBase.read(project_backend)
        return None if base is None else base.attribute_key(attribute)
    assert result_set_id is not None
    result_set = project_backend.indicator_result.get_result_set(
        IndicatorResultSetId(result_set_id)
    )
    if not project_backend.grid_layers.readable([result_set]):
        return None
    definition = project_backend.indicator_catalog.get(result_set.indicator_slug)
    rule = block_rule(definition.unit, definition.aggregation_method)
    return grid_raster_keys(project_backend, {result_set_id: rule}).get(result_set_id)


def grid_raster_keys(
    project_backend: ProjectBackend, rules: Mapping[UUID, BlockRule]
) -> dict[UUID, str]:
    """The key of the grid raster of each result set, given its block rule: what
    every key shares is read once. Empty with no lattice; a weighted one is left out
    with no population."""
    base = _KeyBase.read(project_backend)
    if base is None:
        return {}
    return {
        result_set_id: key
        for result_set_id, rule in rules.items()
        if (key := base.key(str(result_set_id), rule)) is not None
    }


@dataclass(frozen=True)
class _Cells:
    """Where each in-scope cell sits in the raster, which spans every current cell."""

    index: dict[Any, tuple[int, int]]
    shape: tuple[int, int]
    transform: Affine

    @classmethod
    def read(cls, project_backend: ProjectBackend, lattice: Lattice) -> _Cells:
        feature = project_backend.feature
        rows = feature.list_current_feature_attribute(
            feature_type_slug=GRID, attribute_key="row"
        )
        cols = feature.list_current_feature_attribute(
            feature_type_slug=GRID, attribute_key="col"
        )
        cells = {
            fid: (int(row), int(col))
            for fid, col in cols.items()
            if col is not None and (row := rows.get(fid)) is not None
        }
        if not cells:
            raise OrchestrationInvariantError(
                "the grid's lattice is recorded but no current cell has a row and col"
            )
        row0 = min(r for r, _ in cells.values())
        col0 = min(c for _, c in cells.values())
        height = max(r for r, _ in cells.values()) - row0 + 1
        width = max(c for _, c in cells.values()) - col0 + 1
        scope = reporting_scope_feature_ids(project_backend, GRID)
        a, b, c, d, e, f = lattice.transform
        return cls(
            index={
                fid: (r - row0, col - col0)
                for fid, (r, col) in cells.items()
                if scope is None or fid in scope
            },
            shape=(height, width),
            # north-up: the window's corner is the cell (row0, col0)'s
            transform=Affine(a, b, c + col0 * a, d, e, f + row0 * e),
        )

    def band(self, values: dict[Any, float | None]) -> np.ndarray:
        """``values`` on the raster; NaN off scope and where a value is missing."""
        out = np.full(self.shape, np.nan, dtype=np.float32)
        for fid, value in values.items():
            at = self.index.get(fid)
            if at is not None and value is not None and math.isfinite(value):
                out[at] = value
        return out


def _write(
    path: Path, crs: str, cells: _Cells, rule: BlockRule, bands: list[np.ndarray]
) -> None:
    staged = path.with_name(f".{uuid4().hex}-{path.name}.tmp")
    height, width = cells.shape
    try:
        with rasterio.open(
            staged,
            "w",
            driver="GTiff",
            width=width,
            height=height,
            count=len(bands),
            dtype="float32",
            crs=crs,
            transform=cells.transform,
            nodata=np.nan,
            tiled=True,
            blockxsize=256,
            blockysize=256,
            compress="deflate",
            predictor=3,
        ) as dst:
            for i, band in enumerate(bands, start=1):
                dst.write(band, i)
            dst.update_tags(GHSCI_RULE=rule)
        durable_replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _grid_bands(
    value: np.ndarray, rule: BlockRule, population: Callable[[], np.ndarray]
) -> list[np.ndarray]:
    """One band, or ``value × w``, ``w`` and ``value`` for ``weighted`` (``w`` the
    population, a missing one read as 0, NaN where the value is)."""
    if rule != "weighted":
        return [value]
    people = np.nan_to_num(population(), nan=0.0)
    weight = np.where(np.isfinite(value), people, np.nan)
    return [(value * weight).astype(np.float32), weight.astype(np.float32), value]


def _link_composite(source: Path, destination: Path) -> None:
    try:
        durable_link(source, destination)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            raise RuntimeError(
                f"composite {source} is on another filesystem than {destination}: "
                "the loaders' store and the artifact root must share one"
            ) from exc
        raise


def composite_raster_source(
    project_backend: ProjectBackend, slug: str, raster_band: str
) -> tuple[str, Path] | None:
    """The key of band ``raster_band`` of the composite layer ``slug``, and its
    loader's file; ``None`` when the layer found no scene or lists no such band."""
    rows = project_backend.feature.list_current_features(
        feature_type_slug=slug, limit=1
    )
    facts = rows[0].attributes_json if rows else {}
    layer_key, path = facts.get("layer_key"), facts.get("path")
    bands = list(facts.get("bands") or [])
    if not (
        layer_key
        and path
        and _LAYER_KEY.fullmatch(str(layer_key))
        and raster_band in bands
    ):
        return None
    band = bands.index(raster_band) + 1
    return composite_raster_key(str(layer_key), band), Path(path)


class RasterKeys(NamedTuple):
    """Raster keys, and whether every layer's was found. A layer whose lookup failed
    may still have its file, so a prune trusts only a ``complete`` set."""

    keys: set[str]
    complete: bool


def _composite_sources(
    project_backend: ProjectBackend,
) -> tuple[list[tuple[str, str, Path]], bool]:
    """``(layer, key, loader file)`` of each composite band the map shows, and
    whether every layer was read. A layer that cannot be read is logged and
    skipped: one never blocks the others."""
    sources: list[tuple[str, str, Path]] = []
    complete = True
    for slug, style in LAYER_REGISTRY.items():
        if style.raster_band is None:
            continue
        try:
            source = composite_raster_source(project_backend, slug, style.raster_band)
        except Exception:  # noqa: BLE001 - one layer never blocks the others
            _log.exception("composite raster %s not found", slug)
            complete = False
            continue
        if source is not None:
            sources.append((slug, *source))
    return sources, complete


_Wanted = tuple[str, str, BlockRule, Callable[[], dict[Any, float | None]]]


def _grid_wanted(
    project_backend: ProjectBackend, base: _KeyBase
) -> tuple[list[_Wanted], bool]:
    """(what it is, key, rule, how to read the values) of every grid raster the map
    shows, and whether every layer's key was found; the values are read only for a
    file that is missing."""
    wanted: list[_Wanted] = []
    complete = True
    population_key = base.attribute_key(POPULATION)
    if population_key is not None:
        read_population = partial(project_backend.grid_layers.values, POPULATION)
        wanted.append((POPULATION, population_key, _ATTRIBUTE_RULE, read_population))
    published = project_backend.grid_layers.readable(
        published_result_sets(project_backend)
    )
    for result_set in published:
        try:
            definition = project_backend.indicator_catalog.get(
                result_set.indicator_slug
            )
            if definition.result_grain != GRID:
                continue
            rule = block_rule(definition.unit, definition.aggregation_method)
            key = base.key(str(result_set.id), rule)
        except Exception:  # noqa: BLE001 - one layer never blocks the others
            _log.exception("no raster key for %s", result_set.indicator_slug)
            complete = False
            continue
        if key is None:
            continue
        wanted.append(
            (
                f"{result_set.indicator_slug} ({result_set.id})",
                key,
                rule,
                partial(result_set_values, project_backend, result_set),
            )
        )
    return wanted, complete


def current_raster_keys(project_backend: ProjectBackend) -> RasterKeys:
    """Every key the map may draw: the files of ``publish_rasters`` and those of a
    layer with no value yet. Writes nothing, so a caller that must not publish
    (maintenance) can still tell a current file from a superseded one."""
    sources, complete = _composite_sources(project_backend)
    keys = {key for _, key, _ in sources}
    base = _KeyBase.read_for_files(project_backend)
    if base is None:
        return RasterKeys(keys, complete=False)
    wanted, grid_complete = _grid_wanted(project_backend, base)
    keys |= {key for _, key, _, _ in wanted}
    return RasterKeys(keys, complete and grid_complete)


def publish_rasters(project_backend: ProjectBackend, artifact_root: Path) -> RasterKeys:
    """Write the missing grid rasters, link the composite bands, and return every
    current key with a file. A layer with no finite in-scope value has no file and
    no key."""
    directory = rasters_dir(artifact_root)
    directory.mkdir(parents=True, exist_ok=True)
    keys: set[str] = set()
    sources, complete = _composite_sources(project_backend)
    for slug, key, source in sources:
        try:
            destination = directory / f"{key}.tif"
            if not destination.exists():
                _link_composite(source, destination)
        except Exception:  # noqa: BLE001 - one layer never blocks the others
            _log.exception("composite raster %s not published", slug)
            continue
        keys.add(key)
    base = _KeyBase.read_for_files(project_backend)
    if base is None:
        return RasterKeys(keys, complete=False)

    @cache
    def cells() -> _Cells:
        return _Cells.read(project_backend, base.lattice)

    @cache
    def population() -> np.ndarray:
        return cells().band(project_backend.grid_layers.values(POPULATION))

    wanted, grid_complete = _grid_wanted(project_backend, base)
    for what, key, rule, read in wanted:
        path = directory / f"{key}.tif"
        try:
            if not path.exists():
                value = cells().band(read())
                if not np.isfinite(value).any():
                    continue
                bands = _grid_bands(value, rule, population)
                _write(path, base.lattice.crs, cells(), rule, bands)
        except Exception:  # noqa: BLE001 - one layer never blocks the others
            _log.exception("grid raster of %s not published", what)
            continue
        keys.add(key)
    return RasterKeys(keys, complete and grid_complete)


def published_composites(artifact_root: Path) -> set[str]:
    """The keys of the composite rasters on disk."""
    stems = (path.stem for path in rasters_dir(artifact_root).glob("*.tif"))
    return {stem for stem in stems if COMPOSITE_KEY.fullmatch(stem)}


def prune_rasters(
    artifact_root: Path, keep: RasterKeys, *, dry_run: bool = False
) -> int:
    """Remove the rasters not in ``keep``, and the temporary files of a write that
    died; the bytes freed. A composite is a hard link: removing it frees nothing
    while its loader's file stands, and never touches that file. An incomplete
    ``keep`` removes nothing: a layer whose key was not found may be current."""
    if not keep.complete:
        _log.warning("a raster key lookup failed: rasters not pruned")
        return 0
    freed = 0
    for path in rasters_dir(artifact_root).glob("*.tif"):
        if path.stem in keep.keys:
            continue
        freed += _remove(path, dry_run)
    for path in rasters_dir(artifact_root).glob(".*.tmp"):
        freed += _remove(path, dry_run)
    return freed


def _remove(path: Path, dry_run: bool) -> int:
    """The bytes ``path`` frees; 0 if another prune removed it first."""
    try:
        stat = path.stat()
        if not dry_run:
            path.unlink()
    except FileNotFoundError:
        return 0
    return stat.st_size if stat.st_nlink == 1 else 0


__all__ = [
    "COMPOSITE_KEY",
    "RASTER_FORMAT_VERSION",
    "RasterKeys",
    "composite_raster_key",
    "composite_raster_source",
    "current_raster_keys",
    "grid_raster_key",
    "grid_raster_keys",
    "prune_rasters",
    "publish_rasters",
    "published_composites",
    "rasters_dir",
]
