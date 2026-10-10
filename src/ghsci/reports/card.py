"""A city's shareable card: its headline whole-city figures on one page, as PNG
or PDF.

The figures are the Overview city summary's (``api.city_summary``), labelled
from the portal metric catalog, and Typst draws them with the report's shipped
fonts (``reports.render``): the card, the summary and the report print the same
numbers in the same type.
"""

from __future__ import annotations

import json
import math
import tempfile
from collections.abc import Mapping, Sequence
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any, Literal

import shapely

from ghsci.reports.figures import _path

#: The headline shares, in the card's order. Public transport is the frequent
#: service share, or any stop where the city has none, as in the report.
_SHARES = (
    "pop_pct_access_500m_convenience_score",
    "pop_pct_access_500m_fresh_food_market_score",
    "pop_pct_access_500m_public_open_space_any_score",
    ("pop_pct_access_500m_pt_gtfs_freq_20_score", "pop_pct_access_500m_pt_any_score"),
    "pop_pct_nh_population_density_meets_threshold",
    "pop_pct_nh_intersection_density_meets_threshold",
)

#: The outline's box, in points: the right-hand column of the card.
_OUTLINE = 220.0


def number(value: float) -> str:
    """As the Overview prints it: whole numbers from 100 up, one decimal below."""
    if abs(value) >= 100:
        return f"{value:,.0f}"
    return f"{value:.1f}".removesuffix(".0")


def card_view(
    *,
    name: str,
    country: str | None,
    values: Mapping[str, float],
    labels: Mapping[str, str],
    computed_at: datetime | None,
) -> dict[str, Any]:
    """What the card prints: ``values`` and ``labels`` by region slug."""
    meta = [country or ""]
    if "region_population" in values:
        meta.append(f"{number(values['region_population'])} people")
    if "region_area_sqkm" in values:
        meta.append(f"{number(values['region_area_sqkm'])} km²")
    stats = []
    for choice in _SHARES:
        slug = next(
            (
                s
                for s in (choice if isinstance(choice, tuple) else (choice,))
                if s in values
            ),
            None,
        )
        if slug is not None:
            stats.append(
                {"value": f"{number(values[slug])}%", "label": labels.get(slug, slug)}
            )
    footer = "Global Healthy & Sustainable City Indicators"
    if computed_at is not None:
        footer = f"Computed {computed_at:%-d %b %Y} · {footer}"
    return {
        "name": name,
        "meta": " · ".join(part for part in meta if part),
        "stats": stats,
        "footer": footer,
    }


def outline_svg(region_wgs84: Any) -> str:
    """The study area's outline, filling a square box: longitude scaled by the
    cosine of the centre's latitude, which is true to shape at a city's size."""
    xmin, ymin, xmax, ymax = region_wgs84.bounds
    k = math.cos(math.radians((ymin + ymax) / 2))
    width, height = (xmax - xmin) * k, ymax - ymin
    s = (_OUTLINE - 4) / max(width, height, 1e-9)
    dx, dy = (_OUTLINE - width * s) / 2, (_OUTLINE - height * s) / 2

    def to_box(xy: Any) -> Any:
        xy = xy.copy()
        xy[:, 0] = dx + (xy[:, 0] - xmin) * k * s
        xy[:, 1] = dy + (ymax - xy[:, 1]) * s
        return xy

    path = _path(shapely.transform(region_wgs84, to_box))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_OUTLINE:g} {_OUTLINE:g}" '
        f'width="{_OUTLINE:g}pt" height="{_OUTLINE:g}pt"><path d="{path}" '
        'fill="#e3ecf7" stroke="#3f6fa8" stroke-width="1.5" stroke-linejoin="round" '
        'fill-rule="evenodd"/></svg>'
    )


def render_card(
    view: Mapping[str, Any],
    outline: str | None,
    fmt: Literal["png", "pdf"],
    *,
    font_paths: Sequence[Path] = (),
) -> bytes:
    """The card as PNG (2x) or PDF bytes."""
    import typst

    package = Path(str(resources.files("ghsci.reports")))
    with tempfile.TemporaryDirectory(prefix="ghsci-card-") as tmp:
        root = Path(tmp)
        root.joinpath("card.typ").write_bytes(
            package.joinpath("templates", "card", "card.typ").read_bytes()
        )
        if outline is not None:
            root.joinpath("outline.svg").write_text(outline, "utf-8")
        data: bytes = typst.compile(
            str(root / "card.typ"),
            root=str(root),
            font_paths=[str(package / "fonts"), *map(str, font_paths)],
            ignore_system_fonts=True,
            format=fmt,
            ppi=144.0 if fmt == "png" else None,
            sys_inputs={"view": json.dumps({**view, "outline": outline is not None})},
        )
        return data


__all__ = ["card_view", "number", "outline_svg", "render_card"]
