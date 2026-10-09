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

import json
import math
from collections.abc import Iterable, Sequence
from functools import cache
from importlib import resources
from typing import Any

import numpy as np
import shapely

from ghsci.reports.context import ReportContext

#: matplotlib's default ``MaxNLocator`` steps (``MaxNLocator(nbins)``) and the
#: ``AutoLocator`` steps a colour bar uses when given no locator.
MAX_N_LOCATOR_STEPS = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)
AUTO_LOCATOR_STEPS = (1.0, 2.0, 2.5, 5.0, 10.0)

#: SVG coordinates are rounded to this, in points: well below a printed dot,
#: and it makes the output independent of the last bits PROJ and GEOS produce.
SVG_GRID = 0.1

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
    if index is None:
        return None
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
) -> str:
    """A text-free SVG map: ``cells`` (projected shapely polygons, each with
    its fill colour or None for no fill) inside ``extent``, drawn ``width_pt``
    points wide, with an optional ``boundary`` outline in black at 50% opacity
    (legacy: line width 1, alpha 0.5).

    Cells of one colour are drawn as one path. Coordinates are snapped to a
    0.1 pt grid and normalised, so the same cells give the same bytes on any
    machine.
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

    by_colour: dict[str, list[Any]] = {}
    for geometry, colour in cells:
        if colour is not None:
            by_colour.setdefault(colour, []).append(geometry)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_n(width_pt)} '
        f'{_n(height_pt)}" width="{_n(width_pt)}pt" height="{_n(height_pt)}pt">'
    ]
    for colour in sorted(by_colour):
        shape = to_svg(shapely.union_all(by_colour[colour]))
        opacity = "" if fill_opacity == 1 else f' fill-opacity="{fill_opacity:g}"'
        parts.append(
            f'<path fill="{colour}"{opacity} fill-rule="evenodd" d="{_path(shape)}"/>'
        )
    if boundary is not None:
        outline = to_svg(shapely.boundary(boundary))
        parts.append(
            f'<path fill="none" stroke="#000000" stroke-opacity="0.5" '
            f'stroke-width="1" d="{_path(outline)}"/>'
        )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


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


def report_files(context: ReportContext) -> dict[str, bytes]:
    """The report's figure files, the same in every language, by their path
    in the compile root (``render_pdf(..., files=...)``)."""
    files: dict[str, bytes] = {}
    if context.access_profile:
        bars = [(b.value, b.p25, b.p50, b.p75) for b in context.access_profile]
        files[ACCESS_PROFILE_SVG] = access_profile_svg(bars).encode()
    return files


def _n(value: float) -> str:
    """A coordinate on the 0.1 grid, without a trailing ".0"."""
    text = f"{round(value / SVG_GRID) * SVG_GRID:.1f}"
    return text[:-2] if text.endswith(".0") else text


def _path(geometry: Any) -> str:
    """SVG path data for polygons (closed rings) or lines."""
    commands: list[str] = []
    for part in getattr(geometry, "geoms", [geometry]):
        if part.is_empty:
            continue
        if part.geom_type == "Polygon":
            rings = [part.exterior, *part.interiors]
            for ring in rings:
                xy = list(ring.coords)[:-1]
                commands.append("M" + "L".join(f"{_n(x)} {_n(y)}" for x, y in xy) + "Z")
        else:
            xy = list(part.coords)
            commands.append("M" + "L".join(f"{_n(x)} {_n(y)}" for x, y in xy))
    return "".join(commands)


__all__ = [
    "ACCESS_PROFILE_SVG",
    "AUTO_LOCATOR_STEPS",
    "MAX_N_LOCATOR_STEPS",
    "PT_PER_MM",
    "RADAR_ANGLES",
    "RADAR_CENTRE",
    "RADAR_HEIGHT",
    "RADAR_LABEL_GAP",
    "RADAR_RADIUS",
    "RADAR_WIDTH",
    "SVG_GRID",
    "access_profile_svg",
    "batlow",
    "batlow_hex",
    "colour_index",
    "distribution_extent",
    "eng_mantissa",
    "map_svg",
    "max_n_locator",
    "radar_label_anchor",
    "radar_point",
    "report_files",
    "scale_bar",
    "study_region_extent",
    "tick_space",
]
