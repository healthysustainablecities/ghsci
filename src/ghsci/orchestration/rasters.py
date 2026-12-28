"""What the map draws its value tiles from, published with each run (ADR 0027).

The values are the stored grid layers, ``{artifact root}/grid/{digest}.tif`` (ADR
0028). Each layer on the map is one record, ``{artifact root}/rasters/{key}.json``:
the layer it draws, how, and the mask of the squares it reports on,
``{mask key}.scope.tif`` beside it. Each composite band the map shows is a hard link to
its loader's file, ``{layer key}.v{version}.b{band}.tif``. The directory is the truth:
every file is named by what it holds, written atomically and never rewritten, and the
tile route needs no database.
"""

from __future__ import annotations

import errno
import logging
import math
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, NamedTuple
from uuid import UUID

import numpy as np
import rasterio
from pydantic import BaseModel, StringConstraints
from rasterio.errors import RasterioIOError
from rasterio.io import MemoryFile

from ghsci._hashing import tagged_digest
from ghsci.catalog.imagery_datasets import layer_dataset
from ghsci.spatial._publish import durable_link, staged_file
from ghsci.spatial.grid_file import layer_file, read_grid_file, write_mask_file
from ghsci.spatial.layer_registry import (
    GRID,
    LAYER_REGISTRY,
    POPULATION,
    grid_attribute_layers,
    layer_rule,
)
from ghsci.spatial.pmtiles import scope_digest
from ghsci.spatial.reporting_scope import reporting_scope_feature_ids
from ghsci.spatial.snapshots import published_result_sets
from ghsci.spatial.value_raster import RasterFiles
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.feature import BlockRule, block_rule
from ghsci.storage.interfaces.indicator_result import IndicatorResultSetRow

if TYPE_CHECKING:
    from ghsci.indicators._input_cache import RunScopedInputCache
    from ghsci.indicators.access_views import AccessView

#: Bump whenever the record, the encoding, the block rule or an access view's scoring
#: code changes: every key moves.
RASTER_FORMAT_VERSION = 3

_GRID_KEY = re.compile(r"[0-9a-f]{64}")
_MASK_SUFFIX = ".scope.tif"
_LAYER_KEY = re.compile(r"[0-9a-f]{16,64}")
#: A composite band's key (``composite_raster_key``); its one group is the band.
COMPOSITE_KEY = re.compile(rf"{_LAYER_KEY.pattern}\.v[0-9]+\.b([1-9][0-9]?)")
#: An access view's square raster (``view_raster_key``); its one group is its digest.
_VIEW_KEY = re.compile(r"view-([0-9a-f]{64})")
#: The access view rasters a project keeps, the newest by mtime.
VIEW_RASTERS_KEPT = 64

_log = logging.getLogger(__name__)


def rasters_dir(artifact_root: Path) -> Path:
    """The project's raster directory."""
    return artifact_root / "rasters"


def composite_raster_key(layer_key: str, band: int) -> str:
    """The key of band ``band`` (1-based) of the composite layer ``layer_key``."""
    return f"{layer_key}.v{RASTER_FORMAT_VERSION}.b{band}"


_Digest = Annotated[str, StringConstraints(pattern=_GRID_KEY.pattern + "$")]


class _Record(BaseModel):
    """What one layer of the map is drawn from, by digest: ``people`` for the
    ``weighted`` rule only."""

    value: _Digest
    rule: BlockRule
    people: _Digest | None
    scope: _Digest
    grid: _Digest

    @property
    def key(self) -> str:
        return tagged_digest("grid_raster", RASTER_FORMAT_VERSION, self.model_dump())


def _record_path(artifact_root: Path, key: str) -> Path:
    return rasters_dir(artifact_root) / f"{key}.json"


def _mask_path(artifact_root: Path, key: str) -> Path:
    return rasters_dir(artifact_root) / f"{key}{_MASK_SUFFIX}"


def _layer_path(artifact_root: Path, digest: str) -> Path:
    """Where ``ProjectLifecycle.grid_dir`` keeps the stored layer ``digest``."""
    return layer_file(artifact_root / "grid", digest)


def _read_record(path: Path) -> _Record | None:
    """``None`` when it is not there or cannot be read: nothing is drawn from it, and
    the next publication writes it again."""
    try:
        return _Record.model_validate_json(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return None


def raster_files(artifact_root: Path, key: str) -> RasterFiles | None:
    """The files ``key`` draws from; ``None`` for a malformed key, refused before any
    disk access, and when one of them is not there or the record cannot be read."""
    if composite := COMPOSITE_KEY.fullmatch(key):
        files = RasterFiles(
            rasters_dir(artifact_root) / f"{key}.tif", band=int(composite[1])
        )
        return files if files.value.is_file() else None
    if view := _VIEW_KEY.fullmatch(key):
        path = _view_path(artifact_root, view[1])
        # A view's file is named by the view, not by its layer digest: unchecked.
        return _files(
            artifact_root, _read_record(path.with_suffix(".json")), path, check=False
        )
    if not _GRID_KEY.fullmatch(key):
        return None
    record = _read_record(_record_path(artifact_root, key))
    value = None if record is None else _layer_path(artifact_root, record.value)
    return _files(artifact_root, record, value, check=True)


def _files(
    artifact_root: Path, record: _Record | None, value: Path | None, *, check: bool
) -> RasterFiles | None:
    """What ``record`` draws, its values read from ``value``; ``None`` when a file is
    not there. ``check``: the tile route checks each layer against its digest."""
    if record is None or value is None:
        return None
    people = record.people and _layer_path(artifact_root, record.people)
    files = RasterFiles(
        value,
        rule=record.rule,
        scope=_mask_path(artifact_root, record.scope),
        people=people or None,
        grid=record.grid if check else None,
    )
    needed = filter(None, (files.value, files.scope, files.people))
    return files if all(path.is_file() for path in needed) else None


@dataclass(frozen=True)
class _Grid:
    """What the records of one grid share: read once per publication.

    ``layer`` is ``GridLayers.digest``, read once and only for a record that holds
    it."""

    digest: str
    scope: str
    layer: Callable[[str], str | None]

    @classmethod
    def read(cls, project_backend: ProjectBackend) -> _Grid | None:
        grid = project_backend.grid_layers.grid()
        if grid is None:
            return None
        scope = scope_digest(project_backend, GRID)
        return cls(
            digest=grid.grid_digest,
            scope=tagged_digest("scope_mask", grid.grid_digest, scope),
            layer=cache(project_backend.grid_layers.digest),
        )

    @classmethod
    def read_for_files(cls, project_backend: ProjectBackend) -> _Grid | None:
        """``read`` for the files' own upkeep, which says why it does nothing."""
        grid = cls.read(project_backend)
        if grid is None:
            _log.warning("no grid lattice recorded: the grid has no rasters")
        return grid

    def record(self, value: str | None, rule: BlockRule) -> _Record | None:
        """The record of the layer ``value``; ``None`` when it, or the population it
        is weighted by, is not stored."""
        people = self.layer(POPULATION) if rule == "weighted" else None
        if value is None or (rule == "weighted" and people is None):
            return None
        return _Record(
            value=value, rule=rule, people=people, scope=self.scope, grid=self.digest
        )


def attribute_raster_key(
    project_backend: ProjectBackend, attribute: str, rule: BlockRule
) -> str | None:
    """The key of the raster of the grid layer ``attribute`` drawn by ``rule``
    (``layer_rule``); ``None`` with no grid, or when the layer cannot be read."""
    grid = _Grid.read(project_backend)
    if grid is None:
        return None
    record = grid.record(grid.layer(attribute), rule)
    return None if record is None else record.key


def _attribute_records(grid: _Grid) -> list[tuple[str, _Record]]:
    """(layer id, record) of every grid-attribute layer the project stores."""
    found: list[tuple[str, _Record]] = []
    for layer_id, style in grid_attribute_layers():
        attribute = style.choropleth_attribute
        record = (
            None
            if attribute is None
            else grid.record(grid.layer(attribute), layer_rule(style))
        )
        if record is not None:
            found.append((layer_id, record))
    return found


def attribute_raster_keys(project_backend: ProjectBackend) -> dict[str, str]:
    """The raster key of every grid-attribute layer, by layer id, with the grid read
    once. Empty with no grid; a layer that cannot be read is left out."""
    grid = _Grid.read(project_backend)
    if grid is None:
        return {}
    return {layer_id: record.key for layer_id, record in _attribute_records(grid)}


def grid_raster_keys(
    project_backend: ProjectBackend,
    results: Iterable[tuple[IndicatorResultSetRow, BlockRule]],
) -> dict[UUID, str]:
    """The key of the raster of each result on the grid, by its id, given its block
    rule: what every key shares is read once. Empty with no grid; a weighted one is
    left out with no population."""
    grid = _Grid.read(project_backend)
    if grid is None:
        return {}
    return {
        result_set.id: record.key
        for result_set, rule in results
        if (record := grid.record(result_set.grid_layer_digest, rule)) is not None
    }


def _view_path(artifact_root: Path, digest: str) -> Path:
    return rasters_dir(artifact_root) / "views" / f"{digest}.tif"


def past_search(distance_m: float | None, horizon_m: float) -> bool:
    """Whether a square's median walk is past the search: ``None``, or a little beyond
    ``horizon_m``, which caps the network leg alone in one methodology."""
    return distance_m is None or distance_m > horizon_m


def view_raster_key(
    project_backend: ProjectBackend,
    artifact_root: Path,
    key: str,
    view: AccessView,
    *,
    network_mode: str | None,
    per_point: Path,
    published: bool = False,
    input_cache: RunScopedInputCache | None = None,
    raster: Literal["distance", "no_result"] | None = None,
) -> str | None:
    """The key of the square raster of ``view`` of ``key`` (``square_values``, its
    arguments), drawn as the published ``pct_access_500m_<key>_score`` raster is: on
    the grid's lattice, its scope and its block rule (people-weighted for a
    ``weighted_mean``). Written once, named by all it is drawn from: its record (the
    grid, scope, rule and people), whose value is the distances it reads and, for the
    share, the view (with each source's own stored scoring for the ``published`` one).
    The newest ``VIEW_RASTERS_KEPT`` stay. ``None`` with no grid, or no population to
    weight by. ``raster``: instead of the share, by a plain mean block rule, the median
    walk over all the street points of a square, one that reaches nothing the farthest:
    ``distance`` in metres, or ``no_result``, ``1.0`` where it is ``past_search``;
    ``None`` when there are no such squares."""
    from ghsci.indicators.access_views import (
        _published,
        _source_keys,
        distance_set_ids,
        scored_key,
        search_horizon,
        square_values,
    )
    from ghsci.indicators.builtins.destinations import grid_access_slug, score_slug

    grid = _Grid.read(project_backend)
    if grid is None:
        return None
    definition = project_backend.indicator_catalog.get(
        grid_access_slug(scored_key(key))
    )
    scoring: list[object] = []
    if published and raster is None:
        # ``view`` holds one source's parameters; ``pt_any`` scores each at its own.
        sets = project_backend.indicator_result.current_succeeded_sets_by_slug(
            network_mode=network_mode
        )
        scored = (
            [score_slug(source) for source in _source_keys(key, sets)]
            if key == "pt_any"
            else [grid_access_slug(scored_key(key))]
        )
        scoring = [_published(sets, slug).parameters_json for slug in scored]
    values_digest = tagged_digest(
        "access_view_raster" if raster is None else f"access_median_{raster}_raster",
        distance_set_ids(project_backend, key, network_mode=network_mode),
        key,
        # The distances alone make the other two, whatever the view.
        *((view.model_dump(), published, scoring) if raster is None else ()),
    )
    record = grid.record(
        values_digest,
        block_rule(definition.unit, definition.aggregation_method)
        if raster is None
        else "mean",
    )
    if record is None:
        return None
    digest = record.key
    raster_key = f"view-{digest}"
    path = _view_path(artifact_root, digest)
    if raster_files(artifact_root, raster_key) is not None:
        try:
            os.utime(path)  # read again: the newest to keep
            return raster_key
        except FileNotFoundError:  # pruned meanwhile: written again
            pass
    values = square_values(
        project_backend,
        key,
        view.model_copy(update={"statistic": "median_distance"}) if raster else view,
        network_mode=network_mode,
        per_point=per_point,
        published=published,
        input_cache=input_cache,
    )
    if raster:
        horizon = search_horizon(project_backend, key, network_mode=network_mode)
        values = {
            square: 1.0 if raster == "no_result" else median
            for square, median in values.items()
            if past_search(median, horizon) == (raster == "no_result")
        }
        if not values:  # nothing to draw: the tile routes would 404 it
            return None
    path.parent.mkdir(parents=True, exist_ok=True)
    project_backend.grid_layers.write_file(
        path,
        list(values),
        np.array([math.nan if v is None else v for v in values.values()]),
    )
    mask = _mask_path(artifact_root, grid.scope)
    if not mask.is_file():
        write_mask_file(
            mask,
            *project_backend.grid_layers.mask(
                reporting_scope_feature_ids(project_backend, GRID)
            ),
        )
    _write_record(path.with_suffix(".json"), record)
    _prune_views(path.parent)
    return raster_key


def _prune_views(directory: Path) -> None:
    """Keep the newest ``VIEW_RASTERS_KEPT``; another prune may remove one first."""

    def mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except FileNotFoundError:
            return -math.inf

    views = sorted(directory.glob("*.tif"), key=mtime, reverse=True)
    for path in views[VIEW_RASTERS_KEPT:]:
        path.unlink(missing_ok=True)
        path.with_suffix(".json").unlink(missing_ok=True)


def _write_record(path: Path, record: _Record) -> None:
    with staged_file(path) as staged:
        staged.write_text(record.model_dump_json())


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
    project_backend: ProjectBackend, feature_type: str, raster_band: str
) -> tuple[str, Path] | None:
    """The key of band ``raster_band`` of the composite ``feature_type``, and its
    loader's file; ``None`` when it found no scene or lists no such band."""
    rows = project_backend.feature.list_current_features(
        feature_type_slug=feature_type, limit=1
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


def composite_geotiff(
    project_backend: ProjectBackend, artifact_root: Path, feature_type: str
) -> bytes | None:
    """The image of the composite ``feature_type`` as a GeoTIFF to give away: every
    band, named, with its data's credit and its period in the tags (the stored file
    names nothing). Read from the file the map draws; ``None`` when there is none."""
    shown = next(
        s.raster_band
        for s in LAYER_REGISTRY.values()
        if s.feature_type == feature_type and s.raster_band
    )
    source = composite_raster_source(project_backend, feature_type, shown)
    files = source and raster_files(artifact_root, source[0])
    if not files:
        return None
    [feature] = project_backend.feature.list_current_features(
        feature_type_slug=feature_type, limit=1
    )
    facts = feature.attributes_json
    dataset = layer_dataset(feature_type, facts.get("method"))
    tags = {
        "TITLE": dataset.title,
        "ATTRIBUTION": dataset.attribution,
        "LICENCE": dataset.licence,
        "SOURCE": dataset.url,
    }
    if period := facts.get("period"):  # its first day, and the day after its last
        tags["PERIOD_START"], tags["PERIOD_END_EXCLUSIVE"] = map(str, period)
    # ponytail: held in memory (26 MB is the largest seen); a file if one ever is not
    with rasterio.open(files.value) as stored, MemoryFile() as memory:
        with memory.open(**stored.profile) as out:
            out.write(stored.read())
            out.descriptions = tuple(facts["bands"])
            out.update_tags(**tags)
        return bytes(memory.read())


class RasterKeys(NamedTuple):
    """Raster keys, and whether every layer's was found. A layer whose lookup failed
    may still have its file, so a prune trusts only a ``complete`` set."""

    keys: set[str]
    complete: bool


def composite_sources(
    project_backend: ProjectBackend,
) -> tuple[list[tuple[str, str, Path]], bool]:
    """``(layer id, key, loader file)`` of each composite band the map shows, and
    whether every layer was read. A layer that cannot be read is logged and
    skipped: one never blocks the others."""
    sources: list[tuple[str, str, Path]] = []
    complete = True
    for layer_id, style in LAYER_REGISTRY.items():
        if style.raster_band is None:
            continue
        try:
            source = composite_raster_source(
                project_backend, style.feature_type, style.raster_band
            )
        except Exception:  # noqa: BLE001 - one layer never blocks the others
            _log.exception("composite raster %s not found", layer_id)
            complete = False
            continue
        if source is not None:
            sources.append((layer_id, *source))
    return sources, complete


def _grid_wanted(
    project_backend: ProjectBackend, grid: _Grid
) -> tuple[list[tuple[str, _Record]], bool]:
    """(what it is, record) of every grid layer the map shows, and whether every
    layer's was found."""
    wanted = _attribute_records(grid)
    complete = True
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
            record = grid.record(result_set.grid_layer_digest, rule)
        except Exception:  # noqa: BLE001 - one layer never blocks the others
            _log.exception("no raster key for %s", result_set.indicator_slug)
            complete = False
            continue
        if record is not None:
            wanted.append((f"{result_set.indicator_slug} ({result_set.id})", record))
    return wanted, complete


def current_raster_keys(project_backend: ProjectBackend) -> RasterKeys:
    """Every key the map may draw: the files of ``publish_rasters`` and those of a
    layer with no value yet. Writes nothing, so a caller that must not publish
    (maintenance) can still tell a current file from a superseded one."""
    sources, complete = composite_sources(project_backend)
    keys = {key for _, key, _ in sources}
    grid = _Grid.read_for_files(project_backend)
    if grid is None:
        return RasterKeys(keys, complete=False)
    wanted, grid_complete = _grid_wanted(project_backend, grid)
    keys |= {record.key for _, record in wanted}
    return RasterKeys(keys, complete and grid_complete)


def publish_rasters(project_backend: ProjectBackend, artifact_root: Path) -> RasterKeys:
    """Write the missing records of the grid's layers, link the composite bands, and
    return every current key with a file. A layer with no finite in-scope value has no
    record and no key."""
    directory = rasters_dir(artifact_root)
    directory.mkdir(parents=True, exist_ok=True)
    keys: set[str] = set()
    sources, complete = composite_sources(project_backend)
    for layer_id, key, source in sources:
        try:
            destination = directory / f"{key}.tif"
            if not destination.exists():
                _link_composite(source, destination)
        except Exception:  # noqa: BLE001 - one layer never blocks the others
            _log.exception("composite raster %s not published", layer_id)
            continue
        keys.add(key)
    grid = _Grid.read_for_files(project_backend)
    if grid is None:
        return RasterKeys(keys, complete=False)
    mask_path = _mask_path(artifact_root, grid.scope)
    _remove_damaged_mask(mask_path)

    @cache
    def mask() -> np.ndarray:
        """The squares the layers report on, their file written."""
        window, inside = project_backend.grid_layers.mask(
            reporting_scope_feature_ids(project_backend, GRID)
        )
        if not mask_path.is_file():
            write_mask_file(mask_path, window, inside)
        return inside

    wanted, grid_complete = _grid_wanted(project_backend, grid)
    for what, record in wanted:
        key = record.key
        try:
            if raster_files(artifact_root, key) is None:
                layer = _layer_path(artifact_root, record.value)
                value, _ = read_grid_file(layer, grid.digest, record.value)
                if not np.isfinite(value[mask() == 1]).any():
                    continue
                _write_record(_record_path(artifact_root, key), record)
        except Exception:  # noqa: BLE001 - one layer never blocks the others
            _log.exception("grid raster of %s not published", what)
            continue
        keys.add(key)
    return RasterKeys(keys, complete and grid_complete)


def _remove_damaged_mask(path: Path) -> None:
    """So that it is written again: every layer of the grid is drawn through it."""
    if not path.is_file():
        return
    try:
        with rasterio.open(path) as mask:
            mask.read(1)
    except RasterioIOError:
        _log.warning("the scope mask %s cannot be read: it is made again", path)
        path.unlink(missing_ok=True)


def recorded_layers(artifact_root: Path) -> set[str]:
    """The digest of every grid layer a record on disk names: the map may draw it, so
    its file stays (``GridLayers.prune``)."""
    records = [r for p in _records(artifact_root) if (r := _read_record(p))]
    return {r.value for r in records} | {r.people for r in records if r.people}


def _records(artifact_root: Path) -> Iterable[Path]:
    return rasters_dir(artifact_root).glob("*.json")


def published_composites(artifact_root: Path) -> set[str]:
    """The keys of the composite rasters on disk."""
    stems = (path.stem for path in rasters_dir(artifact_root).glob("*.tif"))
    return {stem for stem in stems if COMPOSITE_KEY.fullmatch(stem)}


def prune_grid_layers(project_backend: ProjectBackend, artifact_root: Path) -> None:
    """Remove the grid files that no row and no map record names. Best-effort, and
    never beside a writer (``GridLayers.prune``)."""
    try:
        project_backend.grid_layers.prune(recorded_layers(artifact_root))
    except Exception:  # noqa: BLE001 - retention is fail-open
        _log.exception("superseded grid layers not removed")


def prune_rasters(
    artifact_root: Path, keep: RasterKeys, *, dry_run: bool = False
) -> int:
    """Remove the records and links not in ``keep`` and the records that cannot be
    read, then the masks no record is left to name, and the temporary files of a write
    that died; the bytes freed. A composite is a hard link: removing it frees nothing
    while its loader's file stands, and never touches that file. An incomplete
    ``keep`` removes nothing: a layer whose key was not found may be current."""
    if not keep.complete:
        _log.warning("a raster key lookup failed: rasters not pruned")
        return 0
    directory = rasters_dir(artifact_root)
    stale: list[Path] = []
    masks: set[str] = set()
    for path in _records(artifact_root):
        record = _read_record(path) if path.stem in keep.keys else None
        if record is None:
            stale.append(path)
        else:
            masks.add(record.scope)
    for path in directory.glob("*.tif"):
        mask = path.name.endswith(_MASK_SUFFIX)
        name = path.name.removesuffix(_MASK_SUFFIX) if mask else path.stem
        if name not in (masks if mask else keep.keys):
            stale.append(path)
    stale += directory.glob(".*.tmp")
    return sum(_remove(path, dry_run) for path in stale)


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
    "VIEW_RASTERS_KEPT",
    "RASTER_FORMAT_VERSION",
    "RasterKeys",
    "attribute_raster_key",
    "attribute_raster_keys",
    "composite_geotiff",
    "composite_raster_key",
    "composite_raster_source",
    "composite_sources",
    "current_raster_keys",
    "grid_raster_keys",
    "past_search",
    "prune_grid_layers",
    "prune_rasters",
    "publish_rasters",
    "published_composites",
    "raster_files",
    "rasters_dir",
    "recorded_layers",
    "view_raster_key",
]
