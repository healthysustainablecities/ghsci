"""What changed in OpenStreetMap between the extracts two snapshots keep (ADR 0035).

Both extracts are read with one snapshot's settings: which ways people walk on, which
objects are destinations of each kind, and what is public open space. Nothing here can
tell a place that opened from one that was only then mapped.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict

Unit = Literal["km", "count", "ha"]
Tags = dict[str, str]
#: Coordinates that differ by less, in degrees (a centimetre), are one place.
_SAME_PLACE = 1e-7


class OsmLayerChange(BaseModel):
    """How much of one kind of thing OpenStreetMap has at both dates."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    layer: str
    """``streets``, ``open_space``, or the id of a kind of destination."""
    label: str | None = None
    """The name of the kind of destination."""
    unit: Unit
    older: float
    newer: float
    added: float
    removed: float
    redrawn: float | None
    """In both, with another shape or position. None for open space, which is
    compared as ground covered."""


@dataclass(frozen=True)
class _Rules:
    """What the settings read out of OpenStreetMap."""

    street: Callable[[Tags], bool]
    destinations: list[Any]
    open_space: Callable[[Tags], bool]
    closed_off: Callable[[Tags], bool]
    keys: set[str]
    """An object with none of these tags is nothing here."""
    legacy: bool
    """Whether elements are read as legacy GHSCI's import presents them."""

    @classmethod
    def of(cls, config: Any) -> _Rules:
        from ghsci.indicators.methodology import resolve_methodology
        from ghsci.loaders.builtins import open_space as spaces
        from ghsci.loaders.builtins import poi
        from ghsci.loaders.builtins.network_profiles import resolve_profile
        from ghsci.loaders.taxonomies.id_presets import load_preset_registry

        named = config.poi
        definition = spaces._DEFINITION  # noqa: SLF001 - the loader's own rules

        def open_space(tags: Tags) -> bool:
            return spaces._is_included(tags, definition) and (  # noqa: SLF001
                spaces._is_public_by_tags(  # noqa: SLF001
                    tags,
                    water_feature=spaces._is_water_feature(tags, definition),  # noqa: SLF001
                    d=definition,
                )
            )

        destinations = poi._load_destinations(  # noqa: SLF001
            base_path=Path(named.who_destinations_path or poi._DEFAULT_WHO_YAML),  # noqa: SLF001
            overlay_path=Path(named.layer2_overlay_path)
            if named.layer2_overlay_path
            else None,
            preset_registry=load_preset_registry(Path(named.id_presets_dir))
            if named.id_presets_dir
            else None,
        )
        profile = resolve_profile(config.street_network.profile)
        keys = {"access", "boundary", "highway", "landuse", "place"}
        keys |= {*profile.required_tags, *definition.include_present_keys}
        keys |= definition.exclude_present_keys
        for kind in destinations:
            poi._walk_keys(kind.rule, keys)  # noqa: SLF001
        return cls(
            street=profile.matches,
            destinations=destinations,
            open_space=open_space,
            closed_off=lambda tags: spaces._is_excluded(tags, definition),  # noqa: SLF001
            keys=keys,
            legacy=resolve_methodology(config.methodology).destination_osm_model
            == "legacy",
        )


@dataclass
class _Pieces:
    """Each piece of street between two points: its way, its points, their places."""

    ways: array[int] = field(default_factory=lambda: array("q"))
    points: array[int] = field(default_factory=lambda: array("q"))
    places: array[float] = field(default_factory=lambda: array("d"))

    def add(self, way: Any) -> None:
        nodes = [(n.ref, n.lon, n.lat) for n in way.nodes if n.location.valid()]
        for (a, *here), (b, *there) in zip(nodes, nodes[1:], strict=False):
            self.ways.append(way.id)
            self.points.extend((a, b))
            self.places.extend((*here, *there))


class _Streets:
    """The pieces of street inside the area, one per pair of points."""

    def __init__(self, pieces: _Pieces, area: Any) -> None:
        import shapely
        from pyproj import Geod

        ways = np.array(pieces.ways, dtype=np.int64)
        points = np.array(pieces.points, dtype=np.int64).reshape(-1, 2)
        places = np.array(pieces.places).reshape(-1, 2, 2)
        turned = points[:, 0] > points[:, 1]
        points[turned], places[turned] = points[turned, ::-1], places[turned, ::-1]
        middle = places.mean(axis=1)
        inside = np.flatnonzero(shapely.contains_xy(area, middle[:, 0], middle[:, 1]))
        _, first = np.unique(points[inside], axis=0, return_index=True)
        kept = inside[first]
        self.ways, self.places = ways[kept], places[kept]
        self.pairs = points[kept].copy().view([("a", np.int64), ("b", np.int64)])[:, 0]
        x1, y1, x2, y2 = self.places.reshape(-1, 4).T
        self.km = np.asarray(Geod(ellps="WGS84").inv(x1, y1, x2, y2)[2]) / 1000


@dataclass
class _Extract:
    """What one extract has inside the area."""

    streets: _Streets
    #: Per kind of destination, where each object is.
    destinations: dict[str, dict[str, bytes]]
    open_space: list[Any]
    closed_off: list[Any]


def _read(path: Path, area: Any, rules: _Rules) -> _Extract:
    """One pass over the extract, keeping only what the settings read."""
    import osmium
    import shapely

    from ghsci.loaders.builtins._osm_import import LEGACY_UNIMPORTED_KEYS

    pieces = _Pieces()
    destinations: dict[str, dict[str, bytes]] = {k.id: {} for k in rules.destinations}
    grounds: list[Any] = []
    closed: list[Any] = []
    shapely.prepare(area)
    shapes = osmium.geom.WKBFactory()
    source = osmium.io.File(str(path), "pbf")  # the store names files by hash
    objects: Any = (
        osmium.FileProcessor(source)
        .with_locations()
        .with_areas()
        .with_filter(osmium.filter.KeyFilter(*rules.keys))
    )
    for one in objects:
        tags = dict(one.tags)
        if one.is_way() and rules.street(tags):
            pieces.add(one)
        # A closed way comes again as an area; legacy's import has no other lines.
        if one.is_relation() or (one.is_way() and (rules.legacy or one.is_closed())):
            continue
        if rules.legacy:
            tags = {k: v for k, v in tags.items() if k not in LEGACY_UNIMPORTED_KEYS}
        kinds = [kind.id for kind in rules.destinations if kind.rule.matches(tags)]
        closed_off = one.is_area() and rules.closed_off(tags)
        open_space = one.is_area() and not closed_off and rules.open_space(tags)
        if not (kinds or closed_off or open_space):
            continue
        shape: Any
        try:
            if one.is_node():
                name = f"node/{one.id}"
                shape = shapely.Point(one.location.lon, one.location.lat)
            elif one.is_way():
                name = f"way/{one.id}"
                shape = shapely.from_wkb(shapes.create_linestring(one))
            else:
                name = f"{'way' if one.from_way() else 'relation'}/{one.orig_id()}"
                shape = shapely.from_wkb(shapes.create_multipolygon(one))
        except (RuntimeError, osmium.InvalidLocationError):
            continue  # not a shape: broken, or cut off by the edge of the extract
        if not area.intersects(shape):
            continue
        for kind in kinds:
            destinations[kind][name] = shape.wkb
        if open_space:
            grounds.append(shape)
        if closed_off:
            closed.append(shape)
    return _Extract(_Streets(pieces, area), destinations, grounds, closed)


def _street_change(older: _Streets, newer: _Streets) -> OsmLayerChange:
    """By pieces, as mappers split streets into several ways all the time. A new piece
    of a way that was there before is that way redrawn."""
    _, then, now = np.intersect1d(
        older.pairs, newer.pairs, assume_unique=True, return_indices=True
    )
    moved = (np.abs(older.places[then] - newer.places[now]) > _SAME_PLACE).any((1, 2))
    fresh = np.ones(len(newer.km), dtype=bool)
    fresh[now] = False
    gone = np.ones(len(older.km), dtype=bool)
    gone[then] = False
    known = np.isin(newer.ways, older.ways)
    left = np.isin(older.ways, newer.ways)
    return OsmLayerChange(
        layer="streets",
        unit="km",
        older=float(older.km.sum()),
        newer=float(newer.km.sum()),
        added=float(newer.km[fresh & ~known].sum()),
        removed=float(older.km[gone & ~left].sum()),
        redrawn=float(newer.km[fresh & known].sum() + newer.km[now[moved]].sum()),
    )


def _destination_change(
    kind: Any, older: dict[str, bytes], newer: dict[str, bytes]
) -> OsmLayerChange:
    return OsmLayerChange(
        layer=kind.id,
        label=kind.label,
        unit="count",
        older=len(older),
        newer=len(newer),
        added=len(newer.keys() - older.keys()),
        removed=len(older.keys() - newer.keys()),
        redrawn=sum(older[name] != newer[name] for name in older.keys() & newer.keys()),
    )


def _open_space_change(
    older: _Extract, newer: _Extract, area: Any, metric_crs: str | None
) -> OsmLayerChange:
    """By ground covered: parks lie inside other parks, and are drawn again as one."""
    import shapely

    from ghsci.roi._geometry import resolve_metric_crs
    from ghsci.spatial.geo import reproject_many

    crs = resolve_metric_crs(area, metric_crs)

    def metric(shapes: list[Any]) -> Any:
        valid = shapely.make_valid(np.array(shapes, dtype=object))
        return shapely.union_all(
            shapely.make_valid(reproject_many(valid, src_crs="EPSG:4326", dst_crs=crs))
        )

    whole = metric([area])

    def ground(extract: _Extract) -> Any:
        covered = metric(extract.open_space).difference(metric(extract.closed_off))
        return covered.intersection(whole)

    then, now = ground(older), ground(newer)
    return OsmLayerChange(
        layer="open_space",
        unit="ha",
        older=then.area / 1e4,
        newer=now.area / 1e4,
        added=now.difference(then).area / 1e4,
        removed=then.difference(now).area / 1e4,
        redrawn=None,
    )


def osm_changes(
    older: Path, newer: Path, *, area: Any, config: Any
) -> list[OsmLayerChange]:
    """What the extract ``newer`` has inside ``area`` that ``older`` has not, and the
    reverse, for each thing the ``ProjectConfig`` reads out of OpenStreetMap."""
    rules = _Rules.of(config)
    then, now = (_read(path, area, rules) for path in (older, newer))
    metric_crs = config.metric_crs.id if config.metric_crs is not None else None
    return [
        _street_change(then.streets, now.streets),
        *(
            _destination_change(
                kind, then.destinations[kind.id], now.destinations[kind.id]
            )
            for kind in rules.destinations
        ),
        _open_space_change(then, now, area, metric_crs),
    ]


__all__ = ["OsmLayerChange", "osm_changes"]
