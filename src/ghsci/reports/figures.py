"""Figure building blocks for the spatial report.

Legacy GHSCI draws its report maps with matplotlib (``_utils.py``:
``spatial_dist_map`` :1015-1158, ``threshold_map`` :1161-1297,
``study_region_map`` :3692-4011, ``add_scalebar`` :864-919). The report draws
them as text-free SVG plus template text, so each rule legacy got from
matplotlib is reproduced here and checked against legacy's own matplotlib
(parity step R0):

- colours: the batlow colour map (Crameri 2018) looked up as matplotlib's
  ``Colormap.__call__`` does, after a linear ``Normalize``;
- colour-bar ticks: matplotlib's ``MaxNLocator`` tick choice and
  ``EngFormatter`` labels;
- the scale bar's length and the map extents: legacy's own arithmetic.

These are presentation rules, not analysis.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from functools import cache
from importlib import resources
from itertools import chain, repeat
from pathlib import Path
from typing import Any

import numpy as np
import shapely

from ghsci.reports.context import (
    ReportBasemap,
    ReportContext,
    ReportMap,
    ReportPicture,
    ReportStudyRegion,
)

#: matplotlib's default ``MaxNLocator`` steps (``MaxNLocator(nbins)``) and the
#: ``AutoLocator`` steps a colour bar uses when given no locator.
MAX_N_LOCATOR_STEPS = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)
AUTO_LOCATOR_STEPS = (1.0, 2.0, 2.5, 5.0, 10.0)

#: SVG coordinates are rounded to this, in points: well below a printed dot,
#: and it makes the output independent of the last bits PROJ and GEOS produce.
SVG_GRID = 0.1
_SEAM = 0.2  # the outline that closes the seams between map colours, pt
_GREEN_SPACE = "#8ecc3c"  # legacy's large public green spaces (``_utils.py`` :1568)
_CAPTION_LINE = 16.0  # a caption's line under a colour bar's labels, pt

_ENG_PREFIXES = {-24: "y", -21: "z", -18: "a", -15: "f", -12: "p", -9: "n",
                 -6: "\N{MICRO SIGN}", -3: "m", 0: "", 3: "k", 6: "M", 9: "G",
                 12: "T", 15: "P", 18: "E", 21: "Z", 24: "Y"}  # fmt: skip


@cache
def batlow() -> tuple[tuple[float, float, float], ...]:
    """The 256 batlow colours, verbatim from legacy's ``batlow.py``."""
    text = resources.files(__package__).joinpath("batlow.json").read_text("utf-8")
    return tuple(tuple(rgb) for rgb in json.loads(text)["rgb"])


def colour_index(value: float, vmin: float, vmax: float) -> int | None:
    """The batlow entry matplotlib picks for ``value``; None for NaN (drawn
    transparent). Below ``vmin`` takes the first colour, above ``vmax`` the last,
    as with no ``set_under`` / ``set_over``."""
    if math.isnan(value):
        return None
    span = vmax - vmin
    x = (value - vmin) / span if span else 0.0
    n = len(batlow())
    x *= n
    if x == n:
        x = n - 1
    if x < 0:
        return 0
    if x >= n:
        return n - 1
    return int(x)


def batlow_hex(value: float, vmin: float, vmax: float) -> str | None:
    """``value``'s colour as matplotlib's ``to_hex`` writes it ("#rrggbb")."""
    index = colour_index(value, vmin, vmax)
    return None if index is None else _batlow_hex(index)


@cache
def _batlow_hex(index: int) -> str:
    return "#" + "".join(f"{round(c * 255):02x}" for c in batlow()[index])


def distribution_extent(
    bounds: Sequence[float],
) -> tuple[float, float, float, float]:
    """The data's bounds widened by 10% on each side (legacy ``:1046-1053``)."""
    xmin, ymin, xmax, ymax = bounds
    dx, dy = 0.1 * (xmax - xmin), 0.1 * (ymax - ymin)
    return (xmin - dx, ymin - dy, xmax + dx, ymax + dy)


def study_region_extent(
    region: Sequence[float], all_layers: Sequence[float] | None = None
) -> tuple[float, float, float, float]:
    """The study-region map's window (legacy ``:3785-3837``): the region's
    height plus 10% above and below, 17:11 wide, centred on every layer drawn,
    and widened or shifted so the region with 10% margins stays visible."""
    xmin, ymin, xmax, ymax = region
    dy = 0.1 * (ymax - ymin)
    y_min, y_max = ymin - dy, ymax + dy
    width = (y_max - y_min) * (17 / 11)
    centre_of = all_layers or region
    x_centre = (centre_of[0] + centre_of[2]) / 2
    region_x_min = xmin - 0.1 * (xmax - xmin)
    region_x_max = xmax + 0.1 * (xmax - xmin)
    width = max(width, region_x_max - region_x_min)
    x_min, x_max = x_centre - width / 2, x_centre + width / 2
    if x_min > region_x_min:
        x_min, x_max = region_x_min, region_x_min + width
    if x_max < region_x_max:
        x_min, x_max = region_x_max - width, region_x_max
    return (x_min, y_min, x_max, y_max)


def scale_bar(width_m: float) -> tuple[float, int, str]:
    """``(length in metres, number, CLDR unit)`` of the scale bar for a layer
    ``width_m`` wide: about a third of it in whole kilometres, rounded to the
    nearest 100, 50 or 10 above those sizes; 1000 m when that is 0 km
    (legacy ``:1112-1121`` and ``add_scalebar`` ``:884-893``)."""
    km = int(width_m / 3000)
    if km > 100:
        km = round(km / 100) * 100
    elif km > 50:
        km = round(km / 50) * 50
    elif km > 10:
        km = round(km / 10) * 10
    if km == 0:
        return (1000.0, 1000, "length-meter")
    return (km * 1000.0, km, "kilometer")


def tick_space(axis_length_pt: float, label_size_pt: float = 12.0) -> int:
    """How many ticks matplotlib makes room for along a colour bar: its
    ``XAxis.get_tick_space`` (labels taken as at most three times as wide as
    tall), clipped to 1-9 as ``AutoLocator`` clips it."""
    return int(np.clip(math.floor(axis_length_pt / (label_size_pt * 3)), 1, 9))


def max_n_locator(
    vmin: float,
    vmax: float,
    nbins: int,
    steps: Sequence[float] = MAX_N_LOCATOR_STEPS,
) -> list[float]:
    """The ticks of matplotlib's ``MaxNLocator(nbins, steps=steps)`` over
    ``[vmin, vmax]`` (matplotlib 3.11 ``ticker.py``, default options: no
    integer or symmetric constraint, two ticks at least, no pruning), keeping
    the ones a colour bar shows (inside the range)."""
    if vmax < vmin:
        vmin, vmax = vmax, vmin
    if vmax - vmin < 1e-14:  # matplotlib's ``_nonsingular`` widening
        vmin, vmax = (
            vmin - 1e-13 * max(abs(vmin), 1.0),
            vmax + 1e-13 * max(abs(vmax), 1.0),
        )
    dv = abs(vmax - vmin)
    meanv = (vmax + vmin) / 2
    offset = (
        0.0
        if abs(meanv) / dv < 100
        else math.copysign(10 ** (math.log10(abs(meanv)) // 1), meanv)
    )
    scale = 10 ** (math.log10(dv / nbins) // 1)
    lo, hi = vmin - offset, vmax - offset
    base = np.asarray(steps, dtype=float)
    extended = np.concatenate([0.1 * base[:-1], base, [10 * base[1]]]) * scale
    raw_step = (hi - lo) / nbins
    large = np.nonzero(extended >= raw_step)[0]
    istep = int(large[0]) if len(large) else len(extended) - 1
    ticks = np.empty(0)
    for step in extended[: istep + 1][::-1]:
        best = (lo // step) * step
        low = _edge(lo - best, step, offset, lower=True)
        high = _edge(hi - best, step, offset, lower=False)
        ticks = np.arange(low, high + 1) * step + best
        if ((ticks <= hi) & (ticks >= lo)).sum() >= 2:
            break
    shown = ticks + offset
    tolerance = 1e-10 * dv
    return [float(t) for t in shown if vmin - tolerance <= t <= vmax + tolerance]


def _edge(x: float, step: float, offset: float, *, lower: bool) -> float:
    """matplotlib's ``_Edge_integer.le`` (``lower``) / ``.ge``."""
    tol = 1e-10
    if offset:
        tol = min(0.4999, max(1e-10, 10 ** (math.log10(abs(offset) / step) - 12)))
    d, m = divmod(x, step)
    if lower:
        return d + 1 if abs(m / step - 1) < tol else d
    return d if abs(m / step) < tol else d + 1


def eng_mantissa(value: float) -> tuple[float, str]:
    """``(mantissa, SI prefix)`` as matplotlib's ``EngFormatter`` (no fixed
    decimal places) splits a tick value: 5000 -> (5.0, "k"), 0 -> (0.0, "").
    The report formats the mantissa for its language."""
    sign = -1.0 if value < 0 else 1.0
    value = abs(value)
    pow10 = int(math.floor(math.log10(value) / 3) * 3) if value else 0
    pow10 = max(min(pow10, 24), -24)
    mantissa = sign * value / 10.0**pow10
    if abs(float(format(mantissa, "g"))) >= 1000 and pow10 < 24:
        mantissa /= 1000
        pow10 += 3
    return (float(format(mantissa, "g")), _ENG_PREFIXES[pow10])


def map_svg(
    cells: Iterable[tuple[Any, str | None]],
    *,
    extent: Sequence[float],
    width_pt: float,
    fill_opacity: float = 1.0,
    boundary: Any = None,
    on_top: Sequence[Any] = (),
    outline: bool = False,
    overlapping: bool = False,
) -> str:
    """A text-free SVG map: ``cells`` (projected shapely polygons, each with
    its fill colour or None for no fill) inside ``extent``, drawn ``width_pt``
    points wide, over an optional ``boundary`` outline in black at 50% opacity
    (legacy: line width 1, alpha 0.5), under the polygons ``on_top`` in legacy's
    green space green. With ``outline`` every polygon's edge is drawn in white
    over the fills, so neighbours of one colour (areas, not cells) stay apart.

    Cells of one colour are drawn as one path, and ``fill_opacity`` applies to
    the cells as a whole (no seams, no double opacity where colours meet).
    ``overlapping`` polygons (areas that overlap) are filled one by one instead,
    largest first, so an area inside another is painted over it and stays seen.
    An area with no fill is painted white, in its place in that order, over the
    part of it that larger filled areas cover (its intersection with their
    union), so no parent's colour shows through it; where no larger filled area
    covers it over a positive area it gets no fill, and is only outlined, as in
    a file without overlap.
    Coordinates are snapped to a 0.1 pt grid and normalised, so the same cells
    give the same bytes on any machine.
    """
    xmin, ymin, xmax, ymax = extent
    s = width_pt / (xmax - xmin)
    height_pt = (ymax - ymin) * s

    def to_svg(geometry: Any) -> Any:
        flipped = shapely.transform(
            geometry,
            lambda xy: np.column_stack(((xy[:, 0] - xmin) * s, (ymax - xy[:, 1]) * s)),
        )
        return shapely.normalize(shapely.set_precision(flipped, SVG_GRID))

    coloured: list[tuple[Any, str]] = []
    edges: list[Any] = []
    cells = list(cells)
    for geometry, colour in cells:
        if colour is not None:
            coloured.append((geometry, colour))
        if outline:
            edges.append(shapely.boundary(geometry))
    if overlapping:
        fills = _largest_first(cells)
    else:
        by_colour: dict[str, list[Any]] = {}
        for geometry, colour in coloured:
            by_colour.setdefault(colour, []).append(geometry)
        fills = [(_merge(by_colour[colour]), colour) for colour in sorted(by_colour)]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_n(width_pt)} '
        f'{_n(height_pt)}" width="{_n(width_pt)}pt" height="{_n(height_pt)}pt">'
    ]
    if boundary is not None:  # under the cells, as legacy plots it first
        region_edge = to_svg(shapely.boundary(boundary))
        parts.append(
            f'<path fill="none" stroke="#000000" stroke-opacity="0.5" '
            f'stroke-width="1" d="{_path(region_edge)}"/>'
        )
    # One group at the cells' opacity, each colour outlined in itself: where two
    # colours meet they overlap by the outline instead of leaving a hairline
    # seam, and the overlap is composited before the group's opacity applies.
    parts.append("<g>" if fill_opacity == 1 else f'<g opacity="{fill_opacity:g}">')
    for shape, colour in fills:
        parts.append(
            f'<path fill="{colour}" stroke="{colour}" stroke-width="{_SEAM:g}" '
            f'fill-rule="evenodd" d="{_path(to_svg(shape))}"/>'
        )
    parts.append("</g>")
    if edges:  # one path, an edge two polygons share drawn once
        parts.append(
            f'<path fill="none" stroke="#ffffff" stroke-width="{_AREA_EDGE:g}" '
            f'd="{_path(to_svg(shapely.union_all(edges)))}"/>'
        )
    if len(on_top):
        parts.append(
            f'<path fill="{_GREEN_SPACE}" fill-opacity="{fill_opacity:g}" '
            f'fill-rule="evenodd" d="{_path(to_svg(_merge(list(on_top))))}"/>'
        )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


_NO_DATA_FILL = "#ffffff"
"""The fill ``map_svg`` paints an overlapping area with no value in."""

_AREA_EDGE = 0.5
"""The width, in points, of the white edge ``map_svg`` draws around each area."""


def _largest_first(cells: list[tuple[Any, str | None]]) -> list[tuple[Any, str]]:
    """``map_svg``'s fills for areas that overlap: the areas largest first, each
    filled area in its colour, each area with no fill as the white part of it
    that larger filled areas cover (skipped where that part has no area). The
    larger filled areas an area meets are found in a tree of the filled areas,
    so the cost grows with what lies under each area, not with all larger ones."""
    ordered = sorted(cells, key=lambda cell: -shapely.area(cell[0]))
    filled = [i for i, (_, colour) in enumerate(ordered) if colour is not None]
    tree = shapely.STRtree([ordered[i][0] for i in filled])
    fills: list[tuple[Any, str]] = []
    for i, (geometry, colour) in enumerate(ordered):
        if colour is not None:
            fills.append((geometry, colour))
            continue
        under = [
            ordered[filled[k]][0]
            for k in sorted(tree.query(geometry, predicate="intersects"))
            if filled[k] < i
        ]
        if not under:
            continue
        covered = _polygonal(shapely.intersection(geometry, shapely.union_all(under)))
        if shapely.area(covered) > 0:
            fills.append((covered, _NO_DATA_FILL))
    return fills


def _polygonal(geometry: Any) -> Any:
    """The polygons of ``geometry``, without the lines or points an
    intersection leaves where shapes only touch."""
    parts = shapely.get_parts(geometry)
    polygons = parts[shapely.area(parts) > 0]
    return shapely.union_all(polygons) if len(polygons) else shapely.Polygon()


def _merge(geometries: list[Any]) -> Any:
    """``geometries`` as one shape. Grid cells meet edge to edge, vertex on
    vertex (a polygonal coverage), and GEOS merges a coverage by dropping the
    edges two cells share: the same shape as a general union, an order of
    magnitude faster. Cells that overlap or meet off each other's vertices make
    the coverage union raise or come back invalid, and take the general union."""
    try:
        merged = shapely.coverage_union_all(geometries)
    except shapely.errors.GEOSException:
        return shapely.union_all(geometries)
    return merged if merged.is_valid else shapely.union_all(geometries)


#: Points per millimetre. Legacy sizes each figure at twice its millimetre
#: size (``fpdf2_mm_scale``, ``_utils.py:789-794``) and fpdf2 stretches it into
#: its page box; the report does the same with the figure's own coordinates.
PT_PER_MM = 72 / 25.4

#: The access-profile radar (legacy ``Region.access_profile``, ``ghsci.py``
#: :3529-3729), in points with the origin top left: an 80 x 100 mm figure
#: doubled; polar axes square in matplotlib's default subplot box (left 0.125,
#: right 0.9, bottom 0.11, top 0.88) and centred in it; the radial axis runs
#: from -50 (the centre) to 125 (the rim); 0 points up 0.6 pi from east.
ACCESS_PROFILE_SVG = "figures/access-profile.svg"
RADAR_WIDTH = 2 * 80 * PT_PER_MM
RADAR_HEIGHT = 2 * 100 * PT_PER_MM
RADAR_RADIUS = 0.775 * RADAR_WIDTH / 2
RADAR_CENTRE = (0.5125 * RADAR_WIDTH, (1 - 0.495) * RADAR_HEIGHT)
RADAR_ANGLES = tuple(
    float(a) for a in np.linspace(0.15, 2 * np.pi - 0.05, 6, endpoint=False)
)
#: How far beyond the rim matplotlib centres a bar's label (its tick pad of
#: 10 pt and the polar axis's own offset; measured on legacy's figure, P7).
RADAR_LABEL_GAP = 20.5
_RADAR_BAR_WIDTH = 0.52
_RADAR_DOT_RADIUS = math.sqrt(60) / 2  # scatter s=60: a 7.75 pt wide marker
_GREY12 = "#1f1f1f"


def radar_point(theta: float, r: float) -> tuple[float, float]:
    """Where value ``r`` of the radial axis lies on the spoke at ``theta``."""
    distance = (r + 50) / 175 * RADAR_RADIUS
    return _polar(theta, distance)


def radar_label_anchor(theta: float) -> tuple[float, float]:
    """The centre of the label of the bar at ``theta``."""
    return _polar(theta, RADAR_RADIUS + RADAR_LABEL_GAP)


def _polar(theta: float, distance: float) -> tuple[float, float]:
    phi = theta + 0.6 * math.pi
    cx, cy = RADAR_CENTRE
    return (cx + distance * math.cos(phi), cy - distance * math.sin(phi))


def access_profile_svg(bars: Sequence[tuple[float | None, float, float, float]]) -> str:
    """The radar's shapes, text-free: grid circles at 0, 25, 50, 75 and 100;
    one bar per ``(value, p25, p50, p75)`` from 0 to the value in its batlow
    colour at 90% opacity (none for a missing value); the 25-city
    interquartile range as a line and the median as a dot."""
    if len(bars) != len(RADAR_ANGLES):
        raise ValueError(f"the radar has {len(RADAR_ANGLES)} bars, not {len(bars)}")
    cx, cy = RADAR_CENTRE
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_n(RADAR_WIDTH)} '
        f'{_n(RADAR_HEIGHT)}" width="{_n(RADAR_WIDTH)}pt" height="{_n(RADAR_HEIGHT)}pt">'
    ]
    for r in (0, 25, 50, 75, 100):
        parts.append(
            f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="{_n((r + 50) / 175 * RADAR_RADIUS)}" '
            'fill="none" stroke="#b0b0b0" stroke-width="0.8"/>'
        )
    for theta, (value, *_) in zip(RADAR_ANGLES, bars, strict=True):
        if value is None or value <= 0:
            continue
        edge = np.linspace(
            theta - _RADAR_BAR_WIDTH / 2, theta + _RADAR_BAR_WIDTH / 2, 101
        )
        ring = [radar_point(t, value) for t in edge] + [
            radar_point(t, 0) for t in edge[::-1]
        ]
        parts.append(
            f'<path fill="{batlow_hex(value, 0, 100)}" fill-opacity="0.9" '
            f'd="{_path(shapely.Polygon(ring))}"/>'
        )
    for theta, (_, p25, p50, p75) in zip(RADAR_ANGLES, bars, strict=True):
        (x1, y1), (x2, y2) = radar_point(theta, p25), radar_point(theta, p75)
        parts.append(
            f'<path fill="none" stroke="{_GREY12}" stroke-width="1.5" '
            f'd="M{_n(x1)} {_n(y1)}L{_n(x2)} {_n(y2)}"/>'
        )
        x, y = radar_point(theta, p50)
        parts.append(
            f'<circle cx="{_n(x)}" cy="{_n(y)}" r="{_n(_RADAR_DOT_RADIUS)}" '
            f'fill="{_GREY12}" stroke="{_GREY12}" stroke-width="1"/>'
        )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


#: The maps (legacy ``spatial_dist_map`` :1015-1158, ``threshold_map``
#: :1161-1297), in points with the origin top left: 88 x 80 mm doubled.
#: matplotlib lays them out: the map axes at equal aspect with the colour bar
#: appended below (``make_axes_locatable``: 5% of the map's height after a
#: fixed gap), centred in the subplot box; ``tight_layout`` then moves that box
#: so what is drawn ends 1.08 x 10 pt from the figure's edges, measuring once on
#: the first layout. Checked against legacy's figures for a tall, the Las
#: Palmas, and two wide extents (P7).
MAP_WIDTH = 2 * 88 * PT_PER_MM
MAP_HEIGHT = 2 * 80 * PT_PER_MM
_TIGHT_PAD = 1.08 * 10
_TICK_DROP = 3.5 + 3.5  # tick length and label pad below the colour bar
_TICK_TEXT = 12.24  # the box of a 12 pt tick label (measured, P7)
_NORTH_SIZE = 14.0


@dataclass(frozen=True)
class MapKind:
    """How legacy draws one map."""

    threshold: bool
    """A threshold map (``threshold_map``): opaque cells coloured over the
    data's own range, engineering tick labels, the target marked; otherwise a
    distribution map (``spatial_dist_map``): cells at 70% over a fixed range."""
    value_range: tuple[float, float] | None = None
    ticks: tuple[float, ...] = ()
    ramp: tuple[str, str] | None = None
    """The two ends of the colour scale; None for batlow."""
    empty_at_zero: bool = False
    """A value of 0 is not drawn, as a transparent end of a scale."""
    data_ends: bool = False
    """The scale runs over the data, with a tick at each end."""
    classes: int = 0
    """Whole classes from 1, each one colour and one box of the colour bar."""
    captioned: bool = False
    """A caption sits under the colour bar's labels."""

    @property
    def colour_bar_gap(self) -> float:
        return (0.3 if self.threshold else 0.1) * 72

    @property
    def opacity(self) -> float:
        return 1.0 if self.threshold else 0.7


#: ``compile_spatial_map_info`` (``_utils.py`` :802-861) and ``indicators.yml``
#: :171-208. Walkability is clipped to -6..6 with seven ticks (Low, Average,
#: High under three of them); the access maps run 0 to 100 (No, Yes).
MAP_KINDS: dict[str, MapKind] = {
    "walkability": MapKind(False, (-6.0, 6.0), (-6.0, -4.0, -2.0, 0.0, 2.0, 4.0, 6.0)),
    "public_transport": MapKind(False, (0.0, 100.0), (0.0, 100.0)),
    "public_open_space": MapKind(False, (0.0, 100.0), (0.0, 100.0)),
    "population_density": MapKind(True),
    "intersection_density": MapKind(True),
    # Legacy's map of annual mean NDVI at 50 m (``ee_overall_greenery_map``, :1352), as
    # the share of each cell that is green, with its colours.
    "green_cover": MapKind(
        False, (0.0, 100.0), (0.0, 100.0), ramp=("#d1e97c", "#001d00")
    ),
    # Legacy's pink from transparent to solid (:1510): over a greyscale basemap, a
    # scale from white with the cells of no access undrawn.
    "green_space_access": MapKind(
        False,
        (0.0, 100.0),
        (0.0, 100.0),
        ramp=("#ffffff", "#facdfa"),
        empty_at_zero=True,
    ),
    "land_surface_temperature": MapKind(False, data_ends=True, captioned=True),
    # Boxes 1 to 5 run from 1 to 6, with Low and High under the first and the last.
    "heat_vulnerability": MapKind(
        False, (1.0, 6.0), (1.5, 5.5), classes=5, captioned=True
    ),
}


#: An area map that is not its grid map's kind. By area, heat vulnerability is the
#: share of residents in the most vulnerable class, 0 to 100 %, not five classes; and
#: green space access draws 0 % rather than leaving it undrawn.
AREA_MAP_KINDS: dict[str, MapKind] = {
    "heat_vulnerability": MapKind(False, (0.0, 100.0), (0.0, 100.0), captioned=True),
    # An area at 0 % is a value, the ramp's white end; only one with none is unfilled.
    "green_space_access": replace(MAP_KINDS["green_space_access"], empty_at_zero=False),
}


def map_kind(name: str, by_areas: bool) -> MapKind:
    """How a map is drawn: its grid kind, or for areas its ``AREA_MAP_KINDS`` one
    where it has one."""
    return AREA_MAP_KINDS.get(name, MAP_KINDS[name]) if by_areas else MAP_KINDS[name]


def palette(kind: MapKind) -> list[str]:
    """The colours of a map's scale, lowest first."""
    table = [_batlow_hex(i) for i in range(len(batlow()))]
    if kind.classes:
        last = len(table) - 1
        return [table[i * last // (kind.classes - 1)] for i in range(kind.classes)]
    if kind.ramp is None:
        return table
    low, high = (tuple(int(end[i : i + 2], 16) for i in (1, 3, 5)) for end in kind.ramp)
    return [
        "#"
        + "".join(
            f"{round(a + (b - a) * i / (len(table) - 1)):02x}"
            for a, b in zip(low, high, strict=True)
        )
        for i in range(len(table))
    ]


def cell_colour(
    kind: MapKind, value: float, vmin: float, vmax: float, colours: Sequence[str]
) -> str | None:
    """A cell's colour on a map's scale; None to leave it undrawn."""
    if math.isnan(value) or (kind.empty_at_zero and value == 0):
        return None
    if kind.classes:
        return colours[int(value) - 1]
    index = colour_index(value, vmin, vmax)
    return None if index is None else colours[index]


Box = tuple[float, float, float, float]
"""x, y, width, height in points; the origin top left unless said otherwise."""


@dataclass(frozen=True)
class MapLayout:
    ax: Box
    colour_bar: Box
    ticks: tuple[float, ...]
    first_height: float
    """The map's height on the first layout, before ``tight_layout``: legacy
    places the north arrow from it (``add_localised_north_arrow`` :922-964)."""
    scale: float
    """Points per metre."""


def map_layout(
    extent: Sequence[float],
    kind: MapKind,
    vmin: float,
    vmax: float,
    *,
    width_of: Callable[[Sequence[float]], Sequence[float]],
    north_width: float,
    threshold: tuple[float, float] | None = None,
) -> MapLayout:
    """Where matplotlib puts the map and its colour bar. ``width_of(ticks)``
    gives the widths of those ticks' labels in points (only the outer ones
    can widen the margins), ``north_width`` the north arrow's text width, and
    ``threshold`` the target's value and its caption's width."""
    dw, dh = extent[2] - extent[0], extent[3] - extent[1]
    gap = kind.colour_bar_gap
    first = (0.125 * MAP_WIDTH, 0.11 * MAP_HEIGHT, 0.775 * MAP_WIDTH, 0.77 * MAP_HEIGHT)
    ax, cax = _divide(first, dw, dh, gap)
    ticks = _map_ticks(kind, vmin, vmax, cax[2])
    left = [ax[0]]
    right = [ax[0] + ax[2]]
    for tick, width in zip(ticks, width_of(ticks), strict=True):
        if width:  # matplotlib leaves out empty labels
            x = cax[0] + (tick - vmin) / (vmax - vmin) * cax[2]
            left.append(x - width / 2)
            right.append(x + width / 2)
    north = ax[0] + 1.03 * ax[2]
    left.append(north - north_width / 2)
    right.append(north + north_width / 2)
    if threshold is not None:
        x = cax[0] + (threshold[0] - vmin) / (vmax - vmin) * cax[2]
        left.append(x - threshold[1] / 2)
        right.append(x + threshold[1] / 2)
    bottom = cax[1] - _TICK_DROP - _TICK_TEXT
    if kind.captioned:
        bottom -= _CAPTION_LINE
    top = ax[1] + ax[3]  # the north arrow's text hangs from the map's top
    margin_left = max(first[0] - min(left), 0) + _TIGHT_PAD
    margin_right = max(max(right) - first[0] - first[2], 0) + _TIGHT_PAD
    margin_bottom = max(first[1] - bottom, 0) + _TIGHT_PAD
    margin_top = max(top - first[1] - first[3], 0) + _TIGHT_PAD
    box = (
        margin_left,
        margin_bottom,
        MAP_WIDTH - margin_left - margin_right,
        MAP_HEIGHT - margin_bottom - margin_top,
    )
    final_ax, final_cax = _divide(box, dw, dh, gap)
    return MapLayout(
        ax=_top_left(final_ax, MAP_HEIGHT),
        colour_bar=_top_left(final_cax, MAP_HEIGHT),
        ticks=_map_ticks(kind, vmin, vmax, final_cax[2]),
        first_height=ax[3],
        scale=final_ax[2] / dw,
    )


def _divide(box: Box, dw: float, dh: float, gap: float) -> tuple[Box, Box]:
    """``make_axes_locatable`` with ``append_axes("bottom", "5%", pad=gap)``
    on an equal-aspect map, anchored at the centre (origin bottom left)."""
    x, y, w, h = box
    k = min(w / dw, (h - gap) / (1.05 * dh))
    width, height = k * dw, k * 1.05 * dh + gap
    x0, y0 = x + (w - width) / 2, y + (h - height) / 2
    bar = 0.05 * k * dh
    return (x0, y0 + bar + gap, width, k * dh), (x0, y0, width, bar)


def _top_left(box: Box, height: float) -> Box:
    return (box[0], height - box[1] - box[3], box[2], box[3])


def _map_ticks(
    kind: MapKind, vmin: float, vmax: float, bar_width: float
) -> tuple[float, ...]:
    if kind.data_ends:
        return (vmin, vmax)
    if not kind.threshold:
        return kind.ticks
    return tuple(max_n_locator(vmin, vmax, tick_space(bar_width), AUTO_LOCATOR_STEPS))


@dataclass(frozen=True)
class ScaleBar:
    """``add_scalebar`` (:864-919): an ``AnchoredSizeBar`` in the map's top
    left, 0.4 x 12 pt in: the bar, and its label 2 pt below it, both centred
    on the wider of the two."""

    centre: float
    y: float
    length: float
    number: int
    unit: str


def _scale_bar_svg(bar: ScaleBar, height: float) -> str:
    """The bar: legacy's unfilled rectangle 2 m high, outlined at 1 pt. A path,
    not a ``rect``, so a height that rounds to 0 still draws."""
    x = bar.centre - bar.length / 2
    return (
        f'<path fill="none" stroke="#000000" stroke-width="1" d="M{_n(x)} {_n(bar.y)}'
        f'H{_n(x + bar.length)}V{_n(bar.y + height)}H{_n(x)}Z"/>'
    )


def scale_bar_at(
    extent: Sequence[float], layout: MapLayout, label_width: Callable[[int, str], float]
) -> ScaleBar:
    """``label_width(number, unit)``: how wide the bar's label is set, in points."""
    # legacy measures the cells' bounds; the extent is them widened by 10% a side
    return _scale_bar(
        layout.ax[0] + 4.8,
        layout.ax[1] + 4.8,
        (extent[2] - extent[0]) / 1.2,
        layout.scale,
        label_width,
    )


def _scale_bar(
    left: float,
    top: float,
    width_m: float,
    scale: float,
    label_width: Callable[[int, str], float],
) -> ScaleBar:
    """The scale bar for a layer ``width_m`` wide, its box's top left at
    ``left``, ``top``; ``scale`` in points per metre."""
    length_m, number, unit = scale_bar(width_m)
    length = length_m * scale
    wide = max(length, label_width(number, unit))
    return ScaleBar(left + wide / 2, top, length, number, unit)


def north_arrow_tip(layout: MapLayout) -> tuple[float, float]:
    """The arrowhead's tip under the north arrow's text: legacy sets it 14 pt
    and 1 mm below the map's top as fractions of the map's first height."""
    x, y, w, h = layout.ax
    drop = (_NORTH_SIZE + PT_PER_MM) / layout.first_height
    return (x + 1.03 * w, y + drop * h)


def map_overlay_svg(
    layout: MapLayout,
    kind: MapKind,
    vmin: float,
    vmax: float,
    bar: ScaleBar,
    criteria: float | None = None,
) -> str:
    """A map's marks around the cells, text-free: the colour bar (256 batlow
    bands in a black frame) and its ticks, the scale bar, the north arrowhead
    and, on a threshold map, the target's marker."""
    x, y, w, h = layout.colour_bar
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_n(MAP_WIDTH)} '
        f'{_n(MAP_HEIGHT)}" width="{_n(MAP_WIDTH)}pt" height="{_n(MAP_HEIGHT)}pt">'
    ]
    colours = palette(kind)
    band = w / len(colours)
    for i, hexa in enumerate(colours):
        # each band overlaps the next by 0.1 pt, so no seam shows between them
        width = band + (SVG_GRID if i < len(colours) - 1 else 0)
        parts.append(
            f'<rect x="{_n(x + i * band)}" y="{_n(y)}" width="{_n(width)}" '
            f'height="{_n(h)}" fill="{hexa}"/>'
        )
    parts.append(
        f'<rect x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" '
        'fill="none" stroke="#000000" stroke-width="0.8"/>'
    )
    for tick in () if kind.classes else layout.ticks:
        tx = x + (tick - vmin) / (vmax - vmin) * w
        parts.append(
            f'<path fill="none" stroke="#000000" stroke-width="0.8" '
            f'd="M{_n(tx)} {_n(y + h)}L{_n(tx)} {_n(y + h + 3.5)}"/>'
        )
    parts.append(_scale_bar_svg(bar, 2 * layout.scale))
    tip_x, tip_y = north_arrow_tip(layout)
    parts.append(
        f'<path fill="#000000" d="M{_n(tip_x)} {_n(tip_y)}L{_n(tip_x + 4)} '
        f'{_n(tip_y + 12)}L{_n(tip_x - 4)} {_n(tip_y + 12)}Z"/>'
    )
    if criteria is not None:  # marker "v", size 9, at 0.7 of the bar's height
        cx = x + (criteria - vmin) / (vmax - vmin) * w
        cy = y + 0.3 * h
        parts.append(
            f'<path fill="#000000" stroke="#000000" stroke-width="1" '
            f'd="M{_n(cx - 4.5)} {_n(cy - 4.5)}L{_n(cx + 4.5)} {_n(cy - 4.5)}'
            f'L{_n(cx)} {_n(cy + 4.5)}Z"/>'
        )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


#: The study-region map (legacy ``study_region_map``, ``_utils.py``
#: :3692-4011), in points with the origin top left: matplotlib's default
#: 6.4 x 4.8 in figure, the map at equal aspect in the box left by
#: ``subplots_adjust(left=0, bottom=0.1, right=1, top=0.9)``, centred.
CONTEXT_MAP_WIDTH = 6.4 * 72
CONTEXT_MAP_HEIGHT = 4.8 * 72
STUDY_REGION_SVG = "figures/study-region.svg"
_PINK = "#fbd8da"
# "///" as legacy's figure has it: 9 lines an inch (33 px apart at 300 dpi)
_HATCH = 72 / 9


def context_map_ax(extent: Sequence[float]) -> Box:
    dw, dh = extent[2] - extent[0], extent[3] - extent[1]
    k = min(CONTEXT_MAP_WIDTH / dw, 0.8 * CONTEXT_MAP_HEIGHT / dh)
    w, h = k * dw, k * dh
    return (
        (CONTEXT_MAP_WIDTH - w) / 2,
        0.1 * CONTEXT_MAP_HEIGHT + (0.8 * CONTEXT_MAP_HEIGHT - h) / 2,
        w,
        h,
    )


def study_region_map(
    region: Any, urban: Any = None, administrative: Any = None
) -> ReportStudyRegion:
    """The study-region map's layers as legacy draws them, text-free: with
    both boundary layers, the urban area shaded pink at 40%, the
    administrative boundary in pink (2 pt) and the study region hatched
    ``///`` in pink (0.5 pt outline); with neither, the study region outlined
    in pink (2 pt). The window is legacy's (``study_region_extent``)."""
    layers = [g for g in (urban, administrative) if g is not None]
    extent = study_region_extent(
        region.bounds,
        shapely.total_bounds([region, *layers]).tolist() if layers else None,
    )
    xmin, ymin, xmax, ymax = extent
    _, _, width, height = context_map_ax(extent)
    s = width / (xmax - xmin)

    def path(geometry: Any) -> str:
        flipped = shapely.transform(
            geometry,
            lambda xy: np.column_stack(((xy[:, 0] - xmin) * s, (ymax - xy[:, 1]) * s)),
        )
        return _path(shapely.normalize(shapely.set_precision(flipped, SVG_GRID)))

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_n(width)} {_n(height)}" '
        f'width="{_n(width)}pt" height="{_n(height)}pt">',
        f'<defs><pattern id="hatch" patternUnits="userSpaceOnUse" width="{_HATCH:g}" '
        f'height="{_HATCH:g}"><path stroke="{_PINK}" stroke-width="1" '
        f'd="M-1 1L1 -1M0 {_HATCH:g}L{_HATCH:g} 0M{_HATCH - 1:g} {_HATCH + 1:g}'
        f'L{_HATCH + 1:g} {_HATCH - 1:g}"/></pattern></defs>',
    ]
    if layers:
        if urban is not None:
            parts.append(
                f'<path fill="{_PINK}" fill-opacity="0.4" stroke="{_PINK}" stroke-opacity="0.4" '
                f'fill-rule="evenodd" d="{path(urban)}"/>'
            )
        if administrative is not None:
            outline = path(shapely.boundary(administrative))
            parts.append(
                f'<path fill="none" stroke="{_PINK}" stroke-width="2" d="{outline}"/>'
            )
        parts.append(
            f'<path fill="url(#hatch)" stroke="{_PINK}" stroke-width="0.5" '
            f'fill-rule="evenodd" d="{path(region)}"/>'
        )
    else:
        outline = path(shapely.boundary(region))
        parts.append(
            f'<path fill="none" stroke="{_PINK}" stroke-width="2" d="{outline}"/>'
        )
    parts.append("</svg>")
    width_m = region.bounds[2] - region.bounds[0]
    return ReportStudyRegion(
        svg="\n".join(parts) + "\n", extent=extent, width_m=width_m
    )


def context_scale_bar(
    drawn: ReportStudyRegion, label_width: Callable[[int, str], float]
) -> ScaleBar:
    """The scale bar above the study-region map's top left: anchored at
    (-0.02, 1.15) of the map, 0.4 x 12 pt in and 0.2 x 12 pt padded."""
    x, y, w, h = _context_ax(drawn.extent)
    return _scale_bar(
        x - 0.02 * w + 7.2,
        y - 0.15 * h + 7.2,
        drawn.width_m,
        w / (drawn.extent[2] - drawn.extent[0]),
        label_width,
    )


def context_north_tip(extent: Sequence[float]) -> tuple[float, float]:
    """The north arrowhead's tip: 5 mm above the map's top, at 0.99 of its width."""
    x, y, w, _ = _context_ax(extent)
    return (x + 0.99 * w, y - 5 * PT_PER_MM)


def _context_ax(extent: Sequence[float]) -> Box:
    return _top_left(context_map_ax(extent), CONTEXT_MAP_HEIGHT)


def context_overlay_svg(drawn: ReportStudyRegion, bar: ScaleBar) -> str:
    """The study-region map's scale bar and north arrowhead, text-free."""
    x, y, w, _ = _context_ax(drawn.extent)
    scale = w / (drawn.extent[2] - drawn.extent[0])
    tip_x, tip_y = context_north_tip(drawn.extent)
    return (
        "\n".join(
            [
                f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_n(CONTEXT_MAP_WIDTH)} '
                f'{_n(CONTEXT_MAP_HEIGHT)}" width="{_n(CONTEXT_MAP_WIDTH)}pt" height="{_n(CONTEXT_MAP_HEIGHT)}pt">',
                _scale_bar_svg(bar, 2 * scale),
                f'<path fill="#000000" d="M{_n(tip_x)} {_n(tip_y)}L{_n(tip_x + 4)} '
                f'{_n(tip_y + 12)}L{_n(tip_x - 4)} {_n(tip_y + 12)}Z"/>',
                "</svg>",
            ]
        )
        + "\n"
    )


_MEASURE = b"""#let q = json(bytes(sys.inputs.q))
#set text(font: q.fonts, stretch: 100%, size: q.size * 1pt, fallback: false)
#context [#metadata(q.texts.map(t => measure(t).width / 1pt)) <w>]
"""


@cache
def text_widths(
    texts: tuple[str, ...],
    fonts: tuple[str, ...],
    size: float,
    font_paths: Sequence[Path] = (),
) -> tuple[float, ...]:
    """How wide ``texts`` are, in points, set as figure text (regular width) at
    ``size`` in the report's fonts (the shipped ones and ``font_paths``, a
    deployment's): measured by Typst, which sets them."""
    import typst

    found = typst.query(
        _MEASURE,
        "<w>",
        field="value",
        one=True,
        font_paths=_report_fonts(tuple(str(p) for p in font_paths)),
        sys_inputs={"q": json.dumps({"texts": texts, "fonts": fonts, "size": size})},
    )
    return tuple(json.loads(found))


@cache
def _report_fonts(added: tuple[str, ...]) -> Any:
    import typst

    return typst.Fonts(
        include_system_fonts=False,
        include_embedded_fonts=False,
        font_paths=[str(resources.files(__package__).joinpath("fonts")), *added],
    )


def report_map(
    name: str,
    cells: Iterable[tuple[Any, float]],
    boundary: Any,
    criteria: float | None = None,
    on_top: Sequence[Any] = (),
    by_areas: bool = False,
    overlapping: bool = False,
) -> ReportMap:
    """A map for the report: ``cells`` (projected polygons with their value;
    NaN for none) coloured as legacy colours them, inside legacy's extent, with
    the polygons ``on_top`` over them. ``by_areas``: the polygons are custom
    areas, drawn on their area kind (``map_kind``), outlined, and framed on the
    areas and ``boundary`` together;
    ``overlapping``: they overlap, and are painted largest first (``map_svg``)."""
    kind = map_kind(name, by_areas)
    geometries, values = zip(*cells, strict=True)
    finite = [v for v in values if not math.isnan(v)]
    data_min, data_max = (min(finite), max(finite)) if finite else (0.0, 1.0)
    if (kind.data_ends or kind.value_range is None) and data_max == data_min:
        data_max = data_min + 1  # a scale needs two ends (one area: one value)
    vmin, vmax = kind.value_range or (data_min, data_max)
    if name == "walkability":  # clipped before plotting (``_utils.py`` :547-549)
        values = tuple(v if math.isnan(v) else min(6.0, max(-6.0, v)) for v in values)
    # An area map is framed on the city too: areas covering part of it must not
    # crop its boundary. A grid map keeps legacy's extent, the cells'.
    framed = (
        [*geometries, boundary] if by_areas and boundary is not None else geometries
    )
    extent = distribution_extent(shapely.total_bounds(list(framed)).tolist())
    ax, _ = _divide(
        (0.125 * MAP_WIDTH, 0.11 * MAP_HEIGHT, 0.775 * MAP_WIDTH, 0.77 * MAP_HEIGHT),
        extent[2] - extent[0],
        extent[3] - extent[1],
        kind.colour_bar_gap,
    )
    colours = palette(kind)
    svg = map_svg(
        zip(
            geometries,
            (cell_colour(kind, v, vmin, vmax, colours) for v in values),
            strict=True,
        ),
        extent=extent,
        width_pt=ax[2],  # about the drawn width: the boundary stays about 1 pt
        fill_opacity=kind.opacity,
        boundary=boundary,
        on_top=on_top,
        outline=by_areas,
        overlapping=overlapping,
    )
    return ReportMap(
        svg=svg,
        extent=extent,
        data_min=data_min,
        data_max=data_max,
        criteria=criteria,
        by_areas=by_areas,
    )


def report_files(context: ReportContext) -> dict[str, bytes]:
    """The report's figure files, the same in every language, by their path
    in the compile root (``render_pdf(..., files=...)``)."""
    files: dict[str, bytes] = {}
    if context.access_profile:
        bars = [(b.value, b.p25, b.p50, b.p75) for b in context.access_profile]
        files[ACCESS_PROFILE_SVG] = access_profile_svg(bars).encode()
    for name, drawn in context.maps.items():
        files[map_file(name)] = drawn.svg.encode()
    if context.study_region is not None:
        files[STUDY_REGION_SVG] = context.study_region.svg.encode()
    for picture in (context.cover_image, context.introduction_image):
        if picture is not None:
            files[picture_file(picture)] = picture.image
    for imagery in [m.basemap for m in context.maps.values()] + [
        context.study_region.basemap if context.study_region else None
    ]:
        if imagery is not None:
            files[basemap_file(imagery)] = imagery.jpeg
    return files


def picture_file(picture: ReportPicture) -> str:
    """Named by content, with the extension of its format."""
    extension = "png" if picture.image.startswith(b"\x89PNG") else "jpg"
    return f"figures/photo-{hashlib.sha256(picture.image).hexdigest()[:16]}.{extension}"


def basemap_file(imagery: ReportBasemap) -> str:
    """Named by content: maps sharing a window share one file."""
    return f"figures/basemap-{hashlib.sha256(imagery.jpeg).hexdigest()[:16]}.jpg"


def map_file(name: str) -> str:
    return f"figures/map-{name.replace('_', '-')}.svg"


def _n(value: float) -> str:
    """A coordinate on the 0.1 grid, without a trailing ".0"."""
    return _tenths(round(value / SVG_GRID))


def _tenths(steps: int) -> str:
    """``steps`` grid steps, as ``_n`` writes them."""
    text = f"{steps * SVG_GRID:.1f}"
    return text[:-2] if text.endswith(".0") else text


def _path(geometry: Any) -> str:
    """SVG path data for polygons (closed rings) or lines, each coordinate as
    ``_n`` writes it. A map's paths hold millions of coordinates on a few
    thousand grid lines, so each distinct value is written once."""
    parts = shapely.get_parts(geometry)
    parts = parts[~shapely.is_empty(parts)]
    closed = len(parts) > 0 and bool(
        (shapely.get_type_id(parts) == shapely.GeometryType.POLYGON).all()
    )
    lines = shapely.get_rings(parts) if closed else parts
    counts = shapely.get_num_coordinates(lines)
    xy = shapely.get_coordinates(lines)
    if closed:  # a ring's last point repeats its first: "Z" closes it instead
        xy = np.delete(xy, np.cumsum(counts) - 1, axis=0)
        counts = counts - 1
    steps = np.round(xy / SVG_GRID)  # half to even, as round() in _n
    values, index = np.unique(steps, return_inverse=True)
    words = np.array([_tenths(int(v)) for v in values], dtype=object)
    x, y = words[index.reshape(steps.shape)].T
    starts = np.cumsum(counts) - counts
    lead = np.full(len(xy), "L", dtype=object)
    lead[starts] = "M"
    tail = np.full(len(xy), "", dtype=object)
    if closed:
        tail[starts + counts - 1] = "Z"
    return "".join(chain.from_iterable(zip(lead, x, repeat(" "), y, tail)))


__all__ = [
    "ACCESS_PROFILE_SVG",
    "AUTO_LOCATOR_STEPS",
    "CONTEXT_MAP_HEIGHT",
    "CONTEXT_MAP_WIDTH",
    "MAP_HEIGHT",
    "AREA_MAP_KINDS",
    "MAP_KINDS",
    "MAP_WIDTH",
    "MapKind",
    "MapLayout",
    "ScaleBar",
    "MAX_N_LOCATOR_STEPS",
    "PT_PER_MM",
    "RADAR_ANGLES",
    "RADAR_CENTRE",
    "RADAR_HEIGHT",
    "RADAR_LABEL_GAP",
    "RADAR_RADIUS",
    "RADAR_WIDTH",
    "STUDY_REGION_SVG",
    "SVG_GRID",
    "access_profile_svg",
    "basemap_file",
    "batlow",
    "batlow_hex",
    "colour_index",
    "context_map_ax",
    "context_north_tip",
    "context_overlay_svg",
    "context_scale_bar",
    "distribution_extent",
    "eng_mantissa",
    "map_file",
    "map_kind",
    "map_layout",
    "map_overlay_svg",
    "map_svg",
    "picture_file",
    "max_n_locator",
    "north_arrow_tip",
    "radar_label_anchor",
    "radar_point",
    "report_files",
    "report_map",
    "scale_bar",
    "scale_bar_at",
    "study_region_map",
    "text_widths",
    "study_region_extent",
    "tick_space",
]
